"""Static deposit address settings (env ``PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT``)."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

CUSTOMER_REFERENCE_MAXIMUM_LENGTH = 128


class StaticDepositAddressSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Every static address is scanned for good, so this bounds what one account adds to the
    # watcher's scan (its per-tick reads are capped either way; more addresses lengthen a pass).
    maximum_static_deposit_addresses_per_account: int = Field(default=1_000, ge=1)
