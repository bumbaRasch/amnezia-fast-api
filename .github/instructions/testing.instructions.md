---
applyTo: "tests/**/*.py"
---
# Test Rules — AmneziaWG API

## Critical: env vars before app import
`conftest.py` sets `os.environ[...]` BEFORE any `from app.` import — pydantic-settings validates `SecretStr` at import time. If adding a new setting, add its env override in conftest BEFORE the app import block.

## Mock targets: patch the IMPORT location, not the definition
```python
# ✓ Correct — patches where the symbol is imported
patch("app.routers.clients.add_peer_to_server", ...)
patch("app.routers.clients._allocate_ip_from_db", ...)
patch("app.services.expiry.remove_peer_from_server", ...)

# ✗ Wrong — patches where the function is defined (won't work)
patch("app.wg.add_peer_to_server", ...)
```

## Adding a new wg.py function
1. Import it in `app/routers/clients.py`
2. Add a mock entry in `conftest.py` → `_wg_mocks` dict with key = function name
3. Patch target: `"app.routers.clients.{function_name}"`

## Fixture usage (injected by name, never imported)
- `client` — httpx `AsyncClient` with ASGI transport
- `mock_wg` — dict of all WG/Docker mocks, verify via `mock_wg["add_peer_to_server"].assert_awaited_once()`
- `auth_headers` — `{"Authorization": "Bearer <token>"}` from settings
- `db_session_factory` — test `async_sessionmaker` for direct DB access / service patching

## Test structure
- Async API tests: `@pytest.mark.asyncio` + `async def test_*(client, mock_wg, auth_headers)`
- Sync unit tests: plain `def test_*()` — OK for pure functions like `build_client_config`
- DB assertions: open `async with db_session_factory() as db:` and query
- IP mock starts at `10.8.1.3` (`.1` = server, `.2` = reserved)

## Settings patches in unit tests
```python
with patch("app.wg.settings") as mock_settings:
    mock_settings.awg_jc = 5
    mock_settings.awg_h1 = "956725763"
    # ... set all used attrs
```
