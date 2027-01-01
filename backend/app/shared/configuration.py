"""Settings no domain owns: the two DSNs, the log level, the public origin and where outside services answer."""

from enum import StrEnum
from urllib.parse import urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# As text, with its 0x.
# constant: the length of every address column in the database, fixed by the EVM's 20-byte addresses
EVM_ADDRESS_LENGTH = 42
# constant: the length of every hash column in the database, fixed by the EVM's 32-byte hashes
EVM_HASH_LENGTH = 66
# constant: the ids made and stored and the patterns the routes check them with have to agree on it
PUBLIC_ID_RANDOM_PART_LENGTH = 22
# On each domain router rather than on an enclosing router, so a matched route's ``path`` is the full template the
# request log writes (``app.shared.request.route_template``).
# constant: part of every public address of the API, and every router takes it while its file loads
API_PREFIX = "/api/v1"
# constant: the logo addresses clients get and the rate limiter's exception for them have to agree
COIN_LOGOS_PATH_PREFIX = f"{API_PREFIX}/coin-logos/"
# What every paged list takes: how many items a page holds, and the ``next_cursor`` of the page before.
# constant: the documented page size of the public API, a route parameter's default on six lists
DEFAULT_PAGE_LIMIT = 50


class DatabaseSettings(BaseSettings):
    """All a migration needs (``migrations/env.py``)."""

    # A setting that is missing would otherwise show the others, the DSNs' passwords among them.
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    database_url: str = Field(validation_alias="DATABASE_URL", repr=False)


class ApplicationSettings(DatabaseSettings):
    redis_url: str = Field(validation_alias="REDIS_URL", repr=False)
    # The origin pages and links are served from (`https://pay.7331.org`); invoice URLs and refund texts name it.
    # Passkeys belong to its host.
    public_base_url: str = Field(validation_alias="PAY_PUBLIC_BASE_URL")
    # Comma-separated peer IPs whose X-Real-IP is the client IP (the host Caddy, app/shared/request.py); empty: none.
    trusted_proxy_addresses_text: str = Field(default="", validation_alias="PAY_TRUSTED_PROXY_ADDRESSES")
    # The ip-api.com pro key. Empty means no lookup is possible; sign-up screening then goes by
    # PAY_SCREENING_FAIL_CLOSED.
    ip_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="PAY_IP_API_KEY")
    # The sidecar's base URL on the compose network (``http://xmr-scanner:8750``). Empty, or no Monero chain enabled:
    # Monero wallet changes, XMR invoices and XMR links answer 503 `monero_sidecar_unavailable`, the watcher runs
    # no Monero loop (one log line at start), its healthcheck skips Monero chains and `reconcile` warns.
    monero_sidecar_url: str = Field(default="", validation_alias="PAY_MONERO_SIDECAR_URL")


def read_application_settings() -> ApplicationSettings:
    """Checks the site's origin before opening any database or network connections."""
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
