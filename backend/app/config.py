"""Settings no package owns: the two DSNs, the log level and the public origin."""

from enum import StrEnum
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ApplicationSettings(BaseSettings):
    # A setting that is missing would otherwise show the others, the DSNs' passwords among them.
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    database_url: str = Field(validation_alias="DATABASE_URL", repr=False)
    redis_url: str = Field(validation_alias="REDIS_URL", repr=False)
    # The origin pages and links are served from (`https://pay.7331.org`); invoice URLs and refund texts name it.
    # Passkeys belong to its host.
    public_base_url: str = Field(validation_alias="PAY_PUBLIC_BASE_URL")
    # Comma-separated peer IPs whose X-Real-IP is the client IP (the host Caddy, app/shared/request.py); empty: none.
    trusted_proxy_addresses_text: str = Field(default="", validation_alias="PAY_TRUSTED_PROXY_ADDRESSES")
    # true on the testnet sandbox (pay-sandbox.7331.org): every page tells the visitor that its money is testnet money
    # (app/payments/pages/service.py marks the page for the app).
    sandbox: bool = Field(default=False, validation_alias="PAY_SANDBOX")


class ApplicationConfigurationReader:
    """Checks the site's origin before opening any database or network connections."""

    def read_application_settings(self) -> ApplicationSettings:
        settings = ApplicationSettings()
        settings.public_base_url = settings.public_base_url.strip().rstrip("/")
        origin = urlsplit(settings.public_base_url)
        if origin.scheme not in {"https", "http"} or not origin.hostname:
            raise ValueError("PAY_PUBLIC_BASE_URL must be an https:// or http:// URL with a host")
        return settings


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LoggingSettings(BaseSettings):
    """Read when a process configures logging, before any other setting, so it has a default."""

    model_config = SettingsConfigDict(extra="ignore")

    log_level: LogLevel = Field(default=LogLevel.INFO, validation_alias="LOG_LEVEL")
