"""The signature of a webhook delivery the e2e receiver recorded."""

from json_documents import JsonDocuments
from standardwebhooks import Webhook


class WebhookSignatureCheck:
    """Verifies deliveries under one account's webhook secret, as its own server would (Standard Webhooks)."""

    def __init__(self, webhook_secret: str) -> None:
        self.verifier = Webhook(webhook_secret)
        self.documents = JsonDocuments()

    def verify(self, record: dict[str, object]) -> None:
        """Raises unless the record's headers sign its body as it was sent."""
        headers = self.documents.read_object(record, "headers")
        self.verifier.verify(str(record["body"]), {name: str(value) for name, value in headers.items()})
