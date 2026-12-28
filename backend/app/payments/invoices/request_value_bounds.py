"""The request types whose values must be more than their type says, each checked once pydantic has parsed it."""

from datetime import UTC, datetime, timedelta
import math
import re
from typing import Annotated, Protocol

from pydantic import Field, GetCoreSchemaHandler, JsonValue, SecretStr
from pydantic_core import core_schema, to_json

from app.shared.models import SINGLE_LINE_PATTERN

# Room for an order's ids and a few short labels, near Stripe's metadata limits (https://docs.stripe.com/api/metadata).
MAXIMUM_METADATA_KEYS = 50
MAXIMUM_METADATA_KEY_LENGTH = 40
MAXIMUM_METADATA_STRING_LENGTH = 500
MAXIMUM_METADATA_JSON_BYTES = 8 * 1024
# A private view key is 32 bytes, 64 hex characters (https://docs.getmonero.org/cryptography/asymmetric/private-key/).
PRIVATE_VIEW_KEY_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
# A time a request sets lies within this of now, so a typo of a year never reaches the database or the period
# arithmetic.
MAXIMUM_REQUEST_TIME_DISTANCE = timedelta(days=5 * 366)


class RequestValueBounds[Value](Protocol):
    """Annotates a request field: ``require`` answers the value to keep, or raises a ``ValueError`` whose message the
    request's error shows."""

    def __get_pydantic_core_schema__(  # noqa: PLR0917  # pydantic's hook
        self, source_type: type[Value], handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(self.require, schema=handler(source_type))

    def require(self, value: Value) -> Value: ...


class MetadataBounds(RequestValueBounds[dict[str, JsonValue]]):
    """An invoice's metadata: its strings and its whole size as JSON are bounded, since every key and value travels in
    each webhook of the invoice."""

    def require(self, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        self.require_storable(value)
        if len(to_json(value)) > MAXIMUM_METADATA_JSON_BYTES:
            raise ValueError(f"metadata is at most {MAXIMUM_METADATA_JSON_BYTES} bytes as JSON")
        return value

    def require_storable(self, value: JsonValue) -> None:
        """Every string, nested ones and the keys of nested objects too, at most ``MAXIMUM_METADATA_STRING_LENGTH``
        characters and without NUL, and no infinite number: PostgreSQL's jsonb holds neither
        (https://www.postgresql.org/docs/current/datatype-json.html)."""
        match value:
            case str():
                if len(value) > MAXIMUM_METADATA_STRING_LENGTH:
                    raise ValueError(f"a metadata string is at most {MAXIMUM_METADATA_STRING_LENGTH} characters")
                if "\x00" in value:
                    raise ValueError("metadata must not contain NUL characters")
            case dict():
                for nested_key, nested_value in value.items():
                    self.require_storable(nested_key)
                    self.require_storable(nested_value)
            case list():
                for item in value:
                    self.require_storable(item)
            case float() if not math.isfinite(value):
                raise ValueError(f"Out of range float values are not JSON compliant: {value!r}")
            case _:
                pass


class MoneroPrivateViewKeyFormat(RequestValueBounds[SecretStr]):
    """A Monero private view key: 64 hex characters, checked here so the sidecar only ever sees a key of the right
    shape. The error never quotes the key."""

    def require(self, value: SecretStr) -> SecretStr:
        if not PRIVATE_VIEW_KEY_PATTERN.fullmatch(value.get_secret_value()):
            raise ValueError("must be 64 hex characters")
        return value


class NoZoneMeansUTC(RequestValueBounds[datetime]):
    """A time without a zone is UTC, as everywhere in the API."""

    def require(self, value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class RequestTimeBounds(NoZoneMeansUTC):
    """A time a request sets: near enough to now, and with a zone."""

    def require(self, value: datetime) -> datetime:
        moment = super().require(value)
        if abs(moment - datetime.now(UTC)) > MAXIMUM_REQUEST_TIME_DISTANCE:
            raise ValueError("must be within 5 years of now")
        return moment


MetadataKey = Annotated[str, Field(min_length=1, max_length=MAXIMUM_METADATA_KEY_LENGTH, pattern=SINGLE_LINE_PATTERN)]
# The account's own keys and values, sent back on its reads and webhooks only; never shown to the payer.
InvoiceMetadata = Annotated[dict[MetadataKey, JsonValue], Field(max_length=MAXIMUM_METADATA_KEYS), MetadataBounds()]
MoneroPrivateViewKey = Annotated[SecretStr, MoneroPrivateViewKeyFormat()]
UTCTime = Annotated[datetime, NoZoneMeansUTC()]
# A time a request sets (an underpaid invoice's last day, a schedule's start or end).
RequestTime = Annotated[datetime, RequestTimeBounds()]
