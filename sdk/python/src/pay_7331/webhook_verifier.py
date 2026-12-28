import base64
import binascii
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import hashlib
import hmac
import re

from pydantic import SecretStr, ValidationError

from pay_7331.errors import PayResponseError, WebhookVerificationError
from pay_7331.models import WebhookEvent
from pay_7331.transport.models import WebhookBody


class WebhookVerifier:
    """Checks that a webhook delivery really comes from pay-7331, and reads it.

    ``secret`` is the ``whsec_...`` one Settings showed. Deliveries follow Standard Webhooks
    (https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md). One whose timestamp
    is more than ``tolerance_seconds`` from now is refused, so that a captured one cannot be replayed later: keep the
    server's clock in sync."""

    def __init__(self, secret: str | SecretStr, *, tolerance_seconds: int = 300) -> None:
        match secret:
            case SecretStr():
                secret_text = secret.get_secret_value()
            case _:
                secret_text = secret
        prefix, _, encoded_key = secret_text.partition("_")
        try:
            # Padded or not, as the reference library takes it.
            self.signing_key = base64.b64decode(encoded_key + "=" * (-len(encoded_key) % 4), validate=True)
        except (binascii.Error, ValueError):
            self.signing_key = b""
        if prefix != "whsec" or not self.signing_key:
            raise ValueError("secret must be the whole whsec_... webhook secret from Settings, with nothing around it")
        self.tolerance_seconds = tolerance_seconds

    def verify(
        self,
        body: bytes | str,
        *,
        headers: Mapping[str, str] | Iterable[tuple[str, str]],
        accept_tests: bool,
    ) -> WebhookEvent:
        """The delivery's event, or ``WebhookVerificationError``.

        ``body`` is the request body exactly as received: JSON parsed and written again does not match its signature.
        ``headers`` are the request's, in any case.

        ``accept_tests`` has no default, because a test looks real: "Send test event" in Settings signs a paid invoice
        that does not exist. False refuses it; with True, check ``event.is_test`` before you fulfil anything."""
        match body:
            case str():
                body_bytes = body.encode()
            case _:
                body_bytes = body
        header_values = {name.lower(): value for name, value in dict(headers).items()}
        event_id = header_values.get("webhook-id", "")
        timestamp = header_values.get("webhook-timestamp", "")
        signatures = header_values.get("webhook-signature", "")
        if not event_id or not timestamp or not signatures:
            raise WebhookVerificationError("a webhook-id, webhook-timestamp or webhook-signature header is missing")
        # ASCII digits only, and few enough for a date.
        if not re.fullmatch(r"[0-9]{1,11}", timestamp):
            raise WebhookVerificationError("webhook-timestamp is not a number of seconds")
        if abs(datetime.now(timezone.utc).timestamp() - int(timestamp)) > self.tolerance_seconds:
            raise WebhookVerificationError("webhook-timestamp is too far from now")
        signed_content = f"{event_id}.{timestamp}.".encode(errors="surrogatepass") + body_bytes
        signature = b"v1," + base64.b64encode(hmac.new(self.signing_key, signed_content, hashlib.sha256).digest())
        if not any(
            hmac.compare_digest(candidate.encode(errors="surrogatepass"), signature) for candidate in signatures.split()
        ):
            raise WebhookVerificationError("no webhook-signature matches the secret and the body")
        try:
            webhook_body = WebhookBody.model_validate_json(body_bytes)
            event = WebhookEvent.model_validate(
                {
                    "is_test": webhook_body.is_test,
                    "id": event_id,
                    "type": webhook_body.type,
                    "timestamp": webhook_body.timestamp,
                    "data": webhook_body.data,
                }
            )
        except ValidationError as error:
            raise PayResponseError("the signed webhook does not read as an event") from error
        if event.is_test and not accept_tests:
            raise WebhookVerificationError("this is a test delivery, and accept_tests is False")
        return event
