"""Structured JSON logging via structlog.

CQ-7: Replace plain-text logging with structured JSON for
observability (Loki, CloudWatch, ELK, etc.).

Uses ``ProcessorFormatter`` so that **foreign** stdlib logs (uvicorn,
sqlalchemy, asyncpg, etc.) are also rendered as JSON — not just logs
emitted through structlog.

Usage:
    from app.logging_config import setup_logging, get_logger
    setup_logging("INFO")           # call once at startup
    logger = get_logger(__name__)    # per-module logger
"""

from __future__ import annotations

import logging
import sys

import structlog


def setup_logging(log_level: str = "INFO") -> None:
    """Configure structlog + stdlib for unified JSON output.

    1. Shared processors run for **both** structlog and foreign stdlib logs.
    2. ``ProcessorFormatter`` renders everything (including uvicorn/sqlalchemy)
       through the same JSON pipeline.
    3. ``CallsiteParameterAdder`` adds filename/func/lineno for debugging.
    """
    level = getattr(logging, log_level.upper(), logging.INFO)

    timestamper = structlog.processors.TimeStamper(fmt="iso")

    # Processors shared between structlog-originated and foreign stdlib logs
    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        timestamper,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.CallsiteParameterAdder(
            {
                structlog.processors.CallsiteParameter.FILENAME,
                structlog.processors.CallsiteParameter.FUNC_NAME,
                structlog.processors.CallsiteParameter.LINENO,
            }
        ),
    ]

    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # Formatter that renders both structlog and foreign stdlib logs as JSON
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structlog logger bound to the given name."""
    return structlog.get_logger(name)
