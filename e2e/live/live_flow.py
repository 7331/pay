"""What every live flow has: its environment, the production database and its log."""

from decimal import Decimal
import sys
import time
from typing import LiteralString

import httpx2
import psycopg
from pydantic import Field, SecretStr
from pydantic_core import PydanticSerializationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from stack.json_documents import JSONDocuments


def has_secret_value(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value())


def scrub_request_headers(http_request: httpx2.Request) -> None:
    """Removes bearer tokens and session cookies from a sent request so an httpx2 error cannot carry them."""
    http_request.headers.pop("Authorization", None)
    http_request.headers.pop("Cookie", None)


class LiveFlowSettings(BaseSettings):
    """What both live runs read. Keys, tokens and the database URL never show, not even in the error of a missing
    variable, which would otherwise print the others beside it."""

    model_config = SettingsConfigDict(hide_input_in_errors=True)

    database_url: SecretStr = Field(validation_alias="DATABASE_URL")
    public_base_url: str = Field(validation_alias="PAY_PUBLIC_BASE_URL")
    # The API as the run's own container reaches it.
    api_url: str = Field(default="http://api:8000/api/v1", validation_alias="PAY_LIVE_API_URL")
    # None or empty when the wrapper signed nobody up.
    account_username: str | None = Field(default=None, validation_alias="PAY_LIVE_ACCOUNT_USERNAME")
    # An API token of one of the operator's accounts (PAY_OPERATOR_ACCOUNT_IDS): float refunds are only for those
    # accounts' own invoices, so the refund scenarios make theirs with it and the throwaway account's would get none.
    # None or empty: those scenarios are skipped. Never printed.
    operator_api_token: SecretStr | None = Field(default=None, validation_alias="PAY_LIVE_OPERATOR_API_TOKEN")


class PolygonLiveSettings(LiveFlowSettings):
    operator_private_key: SecretStr = Field(validation_alias="PAY_OPERATOR_PRIVATE_KEY_POLYGON")
    account_session_token: SecretStr | None = Field(default=None, validation_alias="PAY_LIVE_ACCOUNT_SESSION_TOKEN")
    # The operator's own payout address: the only destination the float refunds for.
    refundable_destination: str = Field(validation_alias="PAY_DEFAULT_DESTINATION_ADDRESS")
    minimum_refund_usd: Decimal = Field(default=Decimal("1.00"), validation_alias="PAY_MINIMUM_REFUND_USD")


class ArbitrumLiveSettings(LiveFlowSettings):
    operator_private_key: SecretStr = Field(validation_alias="PAY_OPERATOR_PRIVATE_KEY_ARBITRUM")
    account_session_token: SecretStr = Field(validation_alias="PAY_LIVE_ACCOUNT_SESSION_TOKEN")
    # Only the overpaid invoice pays it, so a run without the operator account's token does not need it.
    refundable_destination: str | None = Field(default=None, validation_alias="PAY_DEFAULT_DESTINATION_ADDRESS")


class LiveDatabase:
    """Each statement on its own connection, committed at once."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url.replace("postgresql+psycopg://", "postgresql://")

    async def fetch_rows(self, statement: LiteralString, *, parameters: tuple[object, ...] = ()) -> list[tuple]:
        async with await self.connect() as connection:
            cursor = await connection.execute(statement, parameters)
            return await cursor.fetchall()

    async def connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(self.database_url, autocommit=True)


class LiveFlowLog:
    """Each step as one JSON line on stdout; why a run does not start on stderr."""

    def __init__(self, *, shows_time: bool) -> None:
        self.shows_time = shows_time
        self.documents = JSONDocuments()

    def write(self, step: str, **details: object) -> None:
        clock = {"time": time.strftime("%H:%M:%S")} if self.shows_time else {}
        try:
            line = self.documents.format_line({**clock, "step": step, **details})
        except PydanticSerializationError:
            # An answer quoted here can hold text that is not valid Unicode, and a log line must not stop a run between
            # a payment and what follows it.
            line = self.documents.format_line({**clock, "step": step, "details": ascii(details)})
        print(line, flush=True)  # noqa: T201

    def print_result(self, result: dict[str, object], *, is_indented: bool = True) -> None:
        text = self.documents.format_indented(result) if is_indented else self.documents.format_line(result)
        print(text, flush=True)  # noqa: T201

    def print_error(self, message: str) -> None:
        print(message, file=sys.stderr)  # noqa: T201
