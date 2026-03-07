"""Application configuration loaded from environment / .env file.

All ports (API and AWG) are configurable via environment variables.
Secrets are validated at startup to prevent running with defaults.

CSV fields (AUTH_IP_ALLOWLIST_CSV, API_CORS_ORIGINS_CSV, API_TRUSTED_HOSTS_CSV) are stored as
plain str to avoid pydantic-settings JSON-parse issues, then exposed as lists
via @computed_field.
"""

from __future__ import annotations

from pydantic import SecretStr, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _csv_to_list(raw: str) -> list[str]:
    """Split a comma-separated string into a list, stripping whitespace."""
    return [s.strip() for s in raw.split(",") if s.strip()]


_H_MAX = 4_294_967_295  # uint32


def _parse_h_endpoint(s: str) -> int:
    """Parse a single H value — decimal or 0x-prefixed hex."""
    s = s.strip()
    try:
        return int(s, 16) if s.startswith(("0x", "0X")) else int(s)
    except ValueError:
        raise ValueError(f"invalid H integer: {s!r}") from None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Auth ---
    api_bearer_token: SecretStr
    auth_ip_allowlist_csv: str = ""

    @field_validator("auth_ip_allowlist_csv", mode="before")
    @classmethod
    def _normalise_auth_ip_allowlist(cls, v: object) -> str:
        if isinstance(v, list):
            return ",".join(str(i) for i in v)
        return str(v) if v else ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def auth_ip_allowlist(self) -> list[str]:
        """CQ-3: Renamed from allowed_ips to distinguish from WG AllowedIPs."""
        return _csv_to_list(self.auth_ip_allowlist_csv)

    @field_validator("api_bearer_token", mode="after")
    @classmethod
    def _check_token(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        if raw in (
            "change-me",
            "CHANGE_ME_TO_A_LONG_RANDOM_STRING_AT_LEAST_32_CHARS",
            "",
        ):
            raise ValueError(
                "API_BEARER_TOKEN must be set to a strong random value. "
                'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        if len(raw) < 32:
            raise ValueError("API_BEARER_TOKEN must be at least 32 characters")
        return v

    # --- API server ---
    api_host: str = "127.0.0.1"
    api_port: int = 8000

    # CSV strings — exposed as lists via computed_field
    api_cors_origins_csv: str = ""
    api_trusted_hosts_csv: str = "*"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def api_cors_origins(self) -> list[str]:
        return _csv_to_list(self.api_cors_origins_csv)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def api_trusted_hosts(self) -> list[str]:
        return _csv_to_list(self.api_trusted_hosts_csv)

    # --- Rate limiting (Redis-backed via fastapi-limiter) ---
    redis_url: str = "redis://localhost:6379/0"
    rate_limit_issue_times: int = 10
    rate_limit_issue_window: int = 60  # seconds
    rate_limit_batch_times: int = 3
    rate_limit_batch_window: int = 60  # seconds
    rate_limit_default_times: int = 60
    rate_limit_default_window: int = 60  # seconds

    # --- Client limits ---
    max_clients_per_user: int = 5  # max active clients per user_id (0 = unlimited)

    # --- Expiry checker ---
    expiry_check_interval: int = 300  # seconds between expiry checks (0 = disabled)

    # --- AWG server ---
    awg_container_name: str = "amnezia-awg2"
    awg_config_path: str = "/opt/amnezia/awg/awg0.conf"
    awg_clients_dir: str = "/opt/amnezia/awg/clients"
    awg_interface: str = "awg0"
    awg_endpoint: str = "vpn.example.com:443"
    awg_dns: str = "8.8.8.8"
    awg_subnet: str = "10.8.1.0/24"
    awg_server_listen_port: int = 443

    # AWG obfuscation params
    awg_jc: int = 5
    awg_jmin: int = 100
    awg_jmax: int = 500
    awg_s1: int = 50
    awg_s2: int = 40
    awg_s3: int = 30
    awg_s4: int = 20
    awg_h1: str = "956725763"
    awg_h2: str = "1815549167"
    awg_h3: str = "3739528785"
    awg_h4: str = "1269349381"

    # AWG 2.0 CPS (Custom Protocol Signature) — if awg_i1 is empty, I-chain is skipped
    awg_i1: str = ""
    awg_i2: str = ""
    awg_i3: str = ""
    awg_i4: str = ""
    awg_i5: str = ""

    # ── AWG param validators ──────────────────────────────────────
    # Kernel UAPI limits from amneziawg-linux-kernel-module docs:
    # Jc: 1-128, Jmin: 0-1279, Jmax: Jmin+1 to 1280
    # S1: ≤1132, S2: ≤1188, S3/S4: u16 (no explicit kernel max)
    # H1-H4: unique, 5-4294967295 (__le32 type field)

    @field_validator("awg_jc", mode="after")
    @classmethod
    def _check_jc(cls, v: int) -> int:
        if not 1 <= v <= 128:
            raise ValueError("awg_jc must be 1–128 (junk packet count)")
        return v

    @field_validator("awg_jmin", mode="after")
    @classmethod
    def _check_jmin(cls, v: int) -> int:
        if not 0 <= v <= 1279:
            raise ValueError("awg_jmin must be 0–1279 (min junk packet size)")
        return v

    @field_validator("awg_jmax", mode="after")
    @classmethod
    def _check_jmax(cls, v: int) -> int:
        if not 1 <= v <= 1280:
            raise ValueError("awg_jmax must be 1–1280 (max junk packet size)")
        return v

    @field_validator("awg_s1", mode="after")
    @classmethod
    def _check_s1(cls, v: int) -> int:
        if not 0 <= v <= 1132:
            raise ValueError("awg_s1 must be 0–1132 (init message padding)")
        return v

    @field_validator("awg_s2", mode="after")
    @classmethod
    def _check_s2(cls, v: int) -> int:
        if not 0 <= v <= 1188:
            raise ValueError("awg_s2 must be 0–1188 (response message padding)")
        return v

    @field_validator("awg_s4", mode="after")
    @classmethod
    def _check_s4(cls, v: int) -> int:
        if v < 0:
            raise ValueError("awg_s4 must be non-negative")
        return v

    @field_validator("awg_h1", "awg_h2", "awg_h3", "awg_h4", mode="after")
    @classmethod
    def _check_h_value(cls, v: str) -> str:
        parts = v.split("-", 1)
        try:
            lo = _parse_h_endpoint(parts[0])
            hi = _parse_h_endpoint(parts[1]) if len(parts) == 2 else lo
        except ValueError:
            raise ValueError(
                f"H value must be integer or range (N-M), got: {v}"
            ) from None
        if lo < 5 or hi > _H_MAX:
            raise ValueError(f"H value endpoints must be in [5, {_H_MAX}], got: {v}")
        if hi < lo:
            raise ValueError(f"H range lo must be <= hi, got: {v}")
        return v

    @field_validator("awg_i1", "awg_i2", "awg_i3", "awg_i4", "awg_i5", mode="after")
    @classmethod
    def _check_i_param(cls, v: str) -> str:
        if v and ("\n" in v or "\r" in v or "[" in v):
            raise ValueError(
                "I-param values must not contain newlines or '[' "
                "(config injection protection)"
            )
        return v

    @model_validator(mode="after")
    def _check_awg_cross_params(self) -> Settings:
        if self.awg_s1 + 56 == self.awg_s2:
            raise ValueError(
                f"awg_s1 ({self.awg_s1}) + 56 == awg_s2 ({self.awg_s2}): "
                "init/response packet size collision — change S1 or S2"
            )
        if self.awg_jmax <= self.awg_jmin:
            raise ValueError(
                f"awg_jmax ({self.awg_jmax}) must be > awg_jmin ({self.awg_jmin})"
            )
        return self

    # --- DB ---
    database_url: str = (
        "postgresql+asyncpg://amnezia_api:changeme@localhost:5432/amnezia"
    )
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # --- Logging ---
    log_level: str = "INFO"

    # --- Metrics ---
    enable_metrics: bool = True


settings = Settings()
