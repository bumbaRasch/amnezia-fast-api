---
applyTo: "**/*.py"
---
# Python Coding Rules — AmneziaWG API

## Module structure (every .py file)
- First line after docstring: `from __future__ import annotations`
- Import order: stdlib → third-party → `from app.xxx import yyy` (absolute, never relative)
- Logger: `from app.logging_config import get_logger; logger = get_logger(__name__)` — never `logging.getLogger`
- Metrics: `from app.metrics import COUNTER_NAME` — never `from prometheus_client import ...`

## Type annotations
- Unions: `X | None` — never `Optional[X]`
- Generics: `list[T]`, `set[T]`, `dict[K, V]` — never `List`, `Set`, `Dict` from `typing`
- ORM columns: `Mapped[T]` + `mapped_column()` — never legacy `Column()`
- Pydantic: `model_config = ConfigDict(from_attributes=True)` — never inner `class Config`

## DI & endpoints
- DB session: `db: DB` (from `app.database`) — never raw `Depends(get_db)`
- Auth: `client_ip: AuthIP` (from `app.auth`) — never raw `Depends(require_auth)`
- Client IP: `request.client.host` — never parse `X-Forwarded-For`
- ORM→Pydantic: `Model.model_validate(orm_obj, from_attributes=True)` — never manual field-by-field

## DB & status
- Status in WHERE: `ClientStatus.active.value` (string `"active"`) — never bare `ClientStatus.active` (enum object)
- Session never auto-commits — always explicit `await db.commit()`
- `expire_on_commit=False` — read ORM attrs after commit without refresh
- Single result: `.scalar_one_or_none()` / `.scalar_one()`; list: `.scalars().all()`

## Error handling
- Client errors (4xx): `raise HTTPException(status_code=..., detail=...)`
- Idempotent success: `return JSONResponse(200, headers={"X-Idempotent": "true"})` — never HTTPException for success
- Best-effort cleanup (peer remove, config delete): `try/except Exception` + `logger.exception(...)` — never block the caller
- `IntegrityError` → `await db.rollback()` then `raise HTTPException(409)`

## Logging
- Structured keyword args: `logger.info("msg", key=val)` — never f-strings or `%s` in message
- Truncate secrets: `public_key=pk[:8]` — never log full keys
- Levels: `info` = success ops, `warning` = auth/non-critical fail, `error` = Docker/infra fail, `exception` = catch blocks needing traceback

## Zero-knowledge invariant
- Private keys, PSKs, config_text: generated in memory, returned once on POST, then discarded
- Two response schemas: `ClientIssueResponse` (with secrets) vs `ClientReadResponse` (metadata only)
- Never add secret fields to DB model or GET responses