from datetime import datetime
import math

from pydantic import JsonValue
from pydantic_core import to_json

from app.shared.timestamps import UtcTimestampFormatter


class WebhookBodyWriter:
    """Writes the exact text a webhook delivery stores, signs and sends."""

    def build_webhook_body(
        self, event_type: str, *, occurred_at: datetime, data: JsonValue, is_test: bool = False
    ) -> str:
        """Compact JSON, UTF-8, keys in the spec's order; a test adds ``"test": true`` (a real event has no ``test``
        key, so its body is as before 2026-10-21)."""
        body: dict[str, JsonValue] = {
            "type": event_type,
            "timestamp": UtcTimestampFormatter().format_utc_timestamp(occurred_at),
            "data": data,
        }
        if is_test:
            body["test"] = True
        return self.write_compact_json(body)

    def write_compact_json(self, value: JsonValue) -> str:
        """No spaces, no ``\\u`` escapes for non-ASCII text, and a number with a fraction as Python writes it: an
        invoice's metadata may hold one, and receivers have always been sent ``1e-05``, which ``to_json`` writes
        ``1e-5``."""
        match value:
            case dict():
                members = (f"{to_json(key).decode()}:{self.write_compact_json(item)}" for key, item in value.items())
                return f"{{{','.join(members)}}}"
            case list():
                return f"[{','.join(self.write_compact_json(item) for item in value)}]"
            case float() if math.isfinite(value):
                return repr(value)
            case _:
                return to_json(value, inf_nan_mode="constants").decode()
