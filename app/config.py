"""Application configuration loaded from environment / .env file.

All ports (API and AWG) are configurable via environment variables.
Secrets are validated at startup to prevent running with defaults.

CSV fields (ALLOWED_IPS, API_CORS_ORIGINS, API_TRUSTED_HOSTS) are stored as
plain str to avoid pydantic-settings JSON-parse issues, then exposed as lists
via @computed_field.
"""

from __future__ import annotations

from typing import List

from pydantic import SecretStr, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _csv_to_list(raw: str) -> List[str]:
    """Split a comma-separated string into a list, stripping whitespace."""
    return [s.strip() for s in raw.split(",") if s.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Auth ---
    api_bearer_token: SecretStr
    allowed_ips_csv: str = ""

    @field_validator("allowed_ips_csv", mode="before")
    @classmethod
    def _normalise_allowed_ips(cls, v: object) -> str:
        if isinstance(v, list):
            return ",".join(str(i) for i in v)
        return str(v) if v else ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def allowed_ips(self) -> List[str]:
        return _csv_to_list(self.allowed_ips_csv)

    @field_validator("api_bearer_token", mode="after")
    @classmethod
    def _check_token(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        if raw in ("change-me", "CHANGE_ME_TO_A_LONG_RANDOM_STRING_AT_LEAST_32_CHARS", ""):
            raise ValueError(
                "API_BEARER_TOKEN must be set to a strong random value. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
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
    def api_cors_origins(self) -> List[str]:
        return _csv_to_list(self.api_cors_origins_csv)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def api_trusted_hosts(self) -> List[str]:
        return _csv_to_list(self.api_trusted_hosts_csv)

    # --- Rate limiting ---
    rate_limit_issue: str = "10/minute"
    rate_limit_batch: str = "3/minute"
    rate_limit_default: str = "60/minute"

    # --- Expiry checker ---
    expiry_check_interval: int = 300  # seconds between expiry checks (0 = disabled)

    # --- AWG server ---
    awg_container_name: str = "amnezia-awg"
    awg_config_path: str = "/opt/amnezia/awg/awg0.conf"
    awg_clients_dir: str = "/opt/amnezia/awg/clients"
    awg_interface: str = "awg0"
    awg_endpoint: str = "wgde0.schenkencards.de:45173"
    awg_dns: str = "1.1.1.1"
    awg_subnet: str = "10.8.1.0/24"
    awg_server_listen_port: int = 45173

    # AWG obfuscation params
    awg_jc: int = 4
    awg_jmin: int = 40
    awg_jmax: int = 70
    awg_s1: int = 55
    awg_s2: int = 24
    awg_h1: int = 956725763
    awg_h2: int = 1815549167
    awg_h3: int = 3739528785
    awg_h4: int = 1269349381

    # --- DB ---
    database_url: str = "postgresql+asyncpg://amnezia_api:changeme@localhost:5432/amnezia"
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # --- Logging ---
    log_level: str = "INFO"


settings = Settings()
