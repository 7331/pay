"""The environment variables of the live runs. The production `watcher` service's own settings give most of them; the
run_*.sh wrappers add the throwaway account's session and the operator account's API token."""

from decimal import Decimal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class LiveFlowSettings(BaseSettings):
    """What both live runs read. Keys, tokens and the database URL never show, not even in the error of a missing
    variable, which would otherwise print the others beside it."""

    model_config = SettingsConfigDict(hide_input_in_errors=True)

    database_url: SecretStr = Field(validation_alias="DATABASE_URL")
    public_base_url: str = Field(validation_alias="PAY_PUBLIC_BASE_URL")
    # None or empty when the wrapper signed nobody up.
    account_username: str | None = Field(default=None, validation_alias="PAY_LIVE_ACCOUNT_USERNAME")
    # An API token of one of the operator's accounts (PAY_OPERATOR_ACCOUNT_IDS): float refunds are only for those
    # accounts' own invoices, so the refund scenarios make theirs with it and the throwaway account's would get none.
    # Empty: those scenarios are skipped. Never printed.
    operator_api_token: SecretStr = Field(default=SecretStr(""), validation_alias="PAY_LIVE_OPERATOR_API_TOKEN")


class PolygonLiveSettings(LiveFlowSettings):
    operator_private_key: SecretStr = Field(validation_alias="PAY_OPERATOR_PRIVATE_KEY_POLYGON")
    account_session_token: SecretStr = Field(default=SecretStr(""), validation_alias="PAY_LIVE_ACCOUNT_SESSION_TOKEN")
    # The operator's own payout address: the only destination the float refunds for (PLAN.md section 6).
    refundable_destination: str = Field(validation_alias="PAY_DEFAULT_DESTINATION_ADDRESS")
    minimum_refund_usd: Decimal = Field(default=Decimal("1.00"), validation_alias="PAY_MINIMUM_REFUND_USD")


class ArbitrumLiveSettings(LiveFlowSettings):
    operator_private_key: SecretStr = Field(validation_alias="PAY_OPERATOR_PRIVATE_KEY_ARBITRUM")
    account_session_token: SecretStr = Field(validation_alias="PAY_LIVE_ACCOUNT_SESSION_TOKEN")
    # Only the overpaid invoice pays it, so a run without the operator account's token does not need it.
    refundable_destination: str | None = Field(default=None, validation_alias="PAY_DEFAULT_DESTINATION_ADDRESS")
