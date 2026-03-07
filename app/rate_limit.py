"""Redis-backed rate limiting via fastapi-limiter + pyrate-limiter.

Replaces slowapi to eliminate asyncio.iscoroutinefunction deprecation
on Python 3.14+.  Uses Redis Lua scripts for distributed, atomic
rate-limit enforcement.
"""

from __future__ import annotations

from time import time_ns

import redis.asyncio as aioredis
from fastapi_limiter.depends import RateLimiter
from pyrate_limiter import (
    AbstractBucket,
    BucketFactory,
    Limiter,
    Rate,
    RateItem,
    RedisBucket,
)
from pyrate_limiter.buckets.redis_bucket import LuaScript
from starlette.requests import Request
from starlette.responses import Response

from app.config import settings
from app.logging_config import get_logger

logger = get_logger(__name__)

# ── Module-level state, populated by setup_rate_limiter() ─────────
_issue_rl: RateLimiter | None = None
_batch_rl: RateLimiter | None = None
_default_rl: RateLimiter | None = None


class _RedisBucketFactory(BucketFactory):
    """Per-key BucketFactory backed by Redis sorted sets + Lua."""

    def __init__(
        self,
        rates: list[Rate],
        redis: aioredis.Redis,
        script_hash: str,
        prefix: str,
    ):
        self._rates = rates
        self._redis = redis
        self._script_hash = script_hash
        self._prefix = prefix
        self._buckets: dict[str, RedisBucket] = {}

    def wrap_item(self, name: str, weight: int = 1) -> RateItem:
        return RateItem(name, time_ns() // 1_000_000, weight=weight)

    def get(self, item: RateItem) -> AbstractBucket:
        key = f"{self._prefix}:{item.name}"
        if key not in self._buckets:
            bucket = RedisBucket(self._rates, self._redis, key, self._script_hash)
            self._buckets[key] = bucket
            self.schedule_leak(bucket)
        return self._buckets[key]


def _build_limiter(
    rates: list[Rate],
    redis: aioredis.Redis,
    script_hash: str,
    prefix: str,
) -> Limiter:
    """Create a Limiter backed by a per-key RedisBucketFactory."""
    factory = _RedisBucketFactory(rates, redis, script_hash, prefix)
    return Limiter(factory)


async def setup_rate_limiter() -> aioredis.Redis:
    """Connect to Redis, load Lua script, create limiters.  Called from app lifespan."""
    global _issue_rl, _batch_rl, _default_rl

    conn = aioredis.from_url(settings.redis_url, encoding="utf8")
    script_hash = await conn.script_load(LuaScript.PUT_ITEM)

    _issue_rl = RateLimiter(
        limiter=_build_limiter(
            [
                Rate(
                    settings.rate_limit_issue_times,
                    settings.rate_limit_issue_window * 1000,
                )
            ],
            conn,
            script_hash,
            "awg:rl:issue",
        ),
    )
    _batch_rl = RateLimiter(
        limiter=_build_limiter(
            [
                Rate(
                    settings.rate_limit_batch_times,
                    settings.rate_limit_batch_window * 1000,
                )
            ],
            conn,
            script_hash,
            "awg:rl:batch",
        ),
    )
    _default_rl = RateLimiter(
        limiter=_build_limiter(
            [
                Rate(
                    settings.rate_limit_default_times,
                    settings.rate_limit_default_window * 1000,
                )
            ],
            conn,
            script_hash,
            "awg:rl:default",
        ),
    )

    logger.info("rate limiter ready", redis_url=settings.redis_url)
    return conn


async def teardown_rate_limiter(conn: aioredis.Redis) -> None:
    """Shut down rate limiter and close Redis connection."""
    global _issue_rl, _batch_rl, _default_rl
    _issue_rl = _batch_rl = _default_rl = None
    await conn.aclose()
    logger.info("rate limiter closed")


# ── Dependency functions for route `dependencies=[Depends(...)]` ──


async def require_issue_limit(request: Request, response: Response) -> None:
    """Rate-limit gate for issue / revoke endpoints."""
    if _issue_rl is not None:
        await _issue_rl(request, response)


async def require_batch_limit(request: Request, response: Response) -> None:
    """Rate-limit gate for batch-issue endpoint."""
    if _batch_rl is not None:
        await _batch_rl(request, response)


async def require_default_limit(request: Request, response: Response) -> None:
    """Rate-limit gate for general endpoints."""
    if _default_rl is not None:
        await _default_rl(request, response)
