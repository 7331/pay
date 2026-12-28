"""Settings no package owns: the two DSNs, the log level and the public origin."""

from enum import StrEnum
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, GetCoreSchemaHandler
from pydantic_core import core_schema
from pydantic_settings import BaseSettings, SettingsConfigDict


class PublicBaseURLRequirement:
    """Annotates ``PAY_PUBLIC_BASE_URL``: an http(s) origin with a host, kept without a slash at its end. Passkeys belong
    to that host, and every link we send starts with it."""

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[str], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(self.require_origin, schema=handler(source_type))

    def require_origin(self, value: str) -> str:
        parts = urlsplit(value.strip())
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise ValueError("PAY_PUBLIC_BASE_URL must be an https:// or http:// URL with a host")
        return value.strip().rstrip("/")


class ApplicationSettings(BaseSettings):
    # A setting that is missing would otherwise show the others, the DSNs' passwords among them.
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    database_url: str = Field(validation_alias="DATABASE_URL", repr=False)
    redis_url: str = Field(validation_alias="REDIS_URL", repr=False)
    # The origin pages and links are served from (`https://pay.7331.org`); invoice URLs and refund texts name it.
    public_base_url: Annotated[str, PublicBaseURLRequirement()] = Field(validation_alias="PAY_PUBLIC_BASE_URL")
    # Comma-separated peer IPs whose X-Real-IP is the client IP (the host Caddy, app/shared/request.py); empty: none.
    trusted_proxy_addresses_text: str = Field(default="", validation_alias="PAY_TRUSTED_PROXY_ADDRESSES")
    # true on the testnet sandbox (pay-sandbox.7331.org): every page tells the visitor that its money is testnet money
    # (app/payments/pages/service.py marks the page for the app).
    sandbox: bool = Field(default=False, validation_alias="PAY_SANDBOX")


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class LoggingSettings(BaseSettings):
    """Read when a process configures logging, before any other setting, so it has a default."""

    model_config = SettingsConfigDict(extra="ignore")

    log_level: LogLevel = Field(default=LogLevel.INFO, validation_alias="LOG_LEVEL")
