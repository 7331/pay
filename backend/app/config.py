"""Settings no package owns: the two DSNs, the log level and the public origin."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.enums import LogLevel


class ApplicationSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    database_url: str = Field(validation_alias="DATABASE_URL", repr=False)
    redis_url: str = Field(validation_alias="REDIS_URL", repr=False)
    # The origin pages and links are served from (`https://pay.7331.org`); invoice URLs and refund texts name it.
    public_base_url: str = Field(validation_alias="PAY_PUBLIC_BASE_URL")
    # Comma-separated peer IPs whose X-Real-IP is the client IP (the host Caddy, app/shared/request.py); empty: none.
    trusted_proxy_addresses_text: str = Field(default="", validation_alias="PAY_TRUSTED_PROXY_ADDRESSES")
    # true on the testnet sandbox (pay-sandbox.7331.org, PLAN.md section 16): every page shows "Sandbox — testnet
    # money only" (app/payments/pages/sandbox_page_reader.py marks the page for the app).
    sandbox: bool = Field(default=False, validation_alias="PAY_SANDBOX")


class LoggingSettings(BaseSettings):
    """Read when a process configures logging, before any other setting, so it has a default."""

    model_config = SettingsConfigDict(extra="ignore")

    log_level: LogLevel = Field(default=LogLevel.INFO, validation_alias="LOG_LEVEL")
