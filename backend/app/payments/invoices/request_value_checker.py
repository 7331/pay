from datetime import UTC, datetime, timedelta
import math

from fastapi.exceptions import RequestValidationError
from pydantic import JsonValue
from pydantic_core import to_json

MAXIMUM_METADATA_STRING_LENGTH = 500
MAXIMUM_METADATA_JSON_BYTES = 8 * 1024
# A time a request sets lies within this of now, so a typo of a year never reaches the database or the period
# arithmetic.
MAXIMUM_REQUEST_TIME_DISTANCE = timedelta(days=5 * 366)


class RequestValueChecker:
    """Checks what a request field's type can't say. A wrong value is the same 400 ``validation_error``, with its field."""

    def build_error(self, message: str, *, field: str) -> RequestValidationError:
        return RequestValidationError([{"type": "value_error", "loc": ("body", field), "msg": message}])

    def read_time(self, value: datetime) -> datetime:
        """A time without a zone is UTC, as everywhere in the API."""
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

    def read_time_near_now(self, value: datetime, *, field: str) -> datetime:
        if abs((moment := self.read_time(value)) - datetime.now(UTC)) > MAXIMUM_REQUEST_TIME_DISTANCE:
            raise self.build_error("must be within 5 years of now", field=field)
        return moment

    def check_metadata(self, metadata: dict[str, JsonValue]) -> None:
        """Bounded as a whole, since every key and value travels in each webhook of the invoice."""
        self.check_metadata_value(metadata)
        if len(to_json(metadata)) > MAXIMUM_METADATA_JSON_BYTES:
            raise self.build_error(f"at most {MAXIMUM_METADATA_JSON_BYTES} bytes as JSON", field="metadata")

    def check_metadata_value(self, value: JsonValue) -> None:
        """Bounds every string, nested ones and keys too. PostgreSQL's jsonb holds neither NUL nor an infinite number
        (https://www.postgresql.org/docs/current/datatype-json.html)."""
        match value:
            case str() if len(value) > MAXIMUM_METADATA_STRING_LENGTH or "\x00" in value:
                raise self.build_error(
                    f"a string has at most {MAXIMUM_METADATA_STRING_LENGTH} characters and no NUL", field="metadata"
                )
            case dict():
                for nested_key, nested_value in value.items():
                    self.check_metadata_value(nested_key)
                    self.check_metadata_value(nested_value)
            case list():
                for item in value:
                    self.check_metadata_value(item)
            case float() if not math.isfinite(value):
                raise self.build_error("a number must be finite", field="metadata")
            case _:
                pass
