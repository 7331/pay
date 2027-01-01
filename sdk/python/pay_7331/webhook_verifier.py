import base64
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import hashlib
import hmac
import re

from pydantic import SecretStr
from pydantic_core import from_json

from pay_7331.models import WebhookEvent


class WebhookVerifier:
    """Checks that a webhook delivery really comes from Pay, and reads it. Deliveries follow Standard Webhooks
    (https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md).

    ``secret``: the ``whsec_...`` one Settings showed.
    ``tolerance_seconds``: how far a delivery's timestamp may be from now, so that nobody can send you a captured one
    again later. Keep the server's clock in sync."""

    def __init__(
        self,
        secret: str | SecretStr,
        *,
        tolerance_seconds: int = 300,
        webhook_secret_pattern: re.Pattern[str] = re.compile(r"whsec_(?P<key>[A-Za-z0-9+/]+={0,2})"),
    ) -> None:
        match secret:
            case SecretStr():
                secret_text = secret.get_secret_value()
            case _:
                secret_text = secret
        if (secret_match := webhook_secret_pattern.fullmatch(secret_text)) is None:
            raise ValueError("secret must be the whole whsec_... webhook secret from Settings, with nothing around it")
        # The padding is optional, as in the reference library.
        self.signing_key = base64.b64decode(secret_match["key"] + "=" * (-len(secret_match["key"]) % 4), validate=True)
        self.tolerance_seconds = tolerance_seconds

    def verify(
        self,
        body: bytes | str,
        *,
        headers: Mapping[str, str] | Iterable[tuple[str, str]],
        accept_tests: bool,
    ) -> WebhookEvent | None:
        """The delivery's event, or None when it is not proven to come from Pay, is too old, or is a test you did
        not accept: answer 400 and do nothing else with it. A signed event this release cannot read raises pydantic's
        ``ValidationError``: let your server answer 500, and we send it again.

        ``body``: the request body exactly as received; JSON parsed and written again does not match its signature.
        ``headers``: the request's headers, in any case.
        ``accept_tests``: has no default, because a test looks real ("Send test event" in Settings signs a paid invoice
        that does not exist). False answers None for it; with True, check ``event.is_test`` before you fulfil anything."""
        match body:
            case str():
                body_bytes = body.encode()
            case _:
                body_bytes = body
        header_values = {name.lower(): value for name, value in dict(headers).items()}
        event_id = header_values.get("webhook-id")
        timestamp = header_values.get("webhook-timestamp")
        signatures = header_values.get("webhook-signature")
        if not event_id or not timestamp or not signatures:
            return None
        # ASCII digits only, and few enough for a date.
        if not re.fullmatch(r"[0-9]{1,11}", timestamp):
            return None
        if abs(datetime.now(timezone.utc).timestamp() - int(timestamp)) > self.tolerance_seconds:
            return None
        signed_content = f"{event_id}.{timestamp}.".encode(errors="surrogatepass") + body_bytes
        signature = b"v1," + base64.b64encode(hmac.new(self.signing_key, signed_content, hashlib.sha256).digest())
        if not any(
            hmac.compare_digest(candidate.encode(errors="surrogatepass"), signature) for candidate in signatures.split()
        ):
            return None
        # The event's id travels in the header only.
        event = WebhookEvent.model_validate({**from_json(body_bytes), "id": event_id})
        return event if accept_tests or not event.is_test else None
