import math

from pydantic import JsonValue
from pydantic_core import to_json

from app.payments.invoices.request_value_requirement import RequestValueRequirement

MAXIMUM_METADATA_STRING_LENGTH = 500
MAXIMUM_METADATA_JSON_BYTES = 8 * 1024


class MetadataBounds(RequestValueRequirement[dict[str, JsonValue]]):
    """Annotates an invoice's metadata: its strings and its whole size as JSON are bounded, since every key and value
    travels in each webhook of the invoice."""

    def require(self, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        self.require_bounded_strings(value)
        if self.count_json_bytes(value) > MAXIMUM_METADATA_JSON_BYTES:
            raise ValueError(f"metadata is at most {MAXIMUM_METADATA_JSON_BYTES} bytes as JSON")
        return value

    def require_bounded_strings(self, value: JsonValue) -> None:
        """Every string of the value, nested ones and the keys of nested objects too, at most
        ``MAXIMUM_METADATA_STRING_LENGTH`` characters and without NUL, which PostgreSQL's jsonb cannot hold
        (https://www.postgresql.org/docs/current/datatype-json.html)."""
        match value:
            case str():
                if len(value) > MAXIMUM_METADATA_STRING_LENGTH:
                    raise ValueError(f"a metadata string is at most {MAXIMUM_METADATA_STRING_LENGTH} characters")
                if "\x00" in value:
                    raise ValueError("metadata must not contain NUL characters")
            case dict():
                for nested_key, nested_value in value.items():
                    self.require_bounded_strings(nested_key)
                    self.require_bounded_strings(nested_value)
            case list():
                for item in value:
                    self.require_bounded_strings(item)
            case _:
                pass

    def count_json_bytes(self, value: JsonValue) -> int:
        """The value's size as UTF-8 JSON written with ``", "`` and ``": "`` between items and numbers as Python writes
        them: the form the limit has always been counted in, a little longer than ``to_json``'s compact one."""
        match value:
            case dict():
                members_size = sum(
                    self.count_json_bytes(key) + len(": ") + self.count_json_bytes(nested_value)
                    for key, nested_value in value.items()
                )
                return len("{}") + members_size + len(", ") * max(len(value) - 1, 0)
            case list():
                items_size = sum(self.count_json_bytes(item) for item in value)
                return len("[]") + items_size + len(", ") * max(len(value) - 1, 0)
            case float():
                if not math.isfinite(value):
                    raise ValueError(f"Out of range float values are not JSON compliant: {value!r}")
                return len(repr(value))
            case str() | bool() | None:
                return len(to_json(value))
            case int():
                return len(str(value))
