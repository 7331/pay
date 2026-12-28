"""The webhook receiver as the fork e2e's accounts use it."""

from fork_stack import ForkStack
from json_documents import JSONDocuments
from standardwebhooks import Webhook

DISCORD_DELETED_WEBHOOK_ID = "876543210987654321"


class SignedWebhookDeliveries:
    """Starts the receiver with the answers the scenarios count on and checks what reached it."""

    def __init__(self, stack: ForkStack) -> None:
        self.webhook_receiver = stack.webhook_receiver
        self.documents = JSONDocuments()

    async def start_receiver(self) -> None:
        """The receiver answering 500 to the first ``invoice.paid`` of each webhook-id; as Discord, 429 once to the first
        "Paid" message and 404 to ``DISCORD_DELETED_WEBHOOK_ID``."""
        await self.webhook_receiver.start(
            receiver_environment={
                "WEBHOOK_RECEIVER_FAIL_ONCE_TYPES": "invoice.paid",
                "DISCORD_RECEIVER_DELETED_WEBHOOK_IDS": DISCORD_DELETED_WEBHOOK_ID,
                "DISCORD_RECEIVER_RATE_LIMIT_ONCE_TEXT": "**Paid**",
            }
        )

    def check_signatures(self, records: list[dict[str, object]], *, webhook_secret: str) -> None:
        """Every delivery verifies under the account's secret (Standard Webhooks); the verifier raises on one that does
        not."""
        webhook_verifier = Webhook(webhook_secret)
        for record in records:
            headers = self.documents.read_object(record, "headers")
            webhook_verifier.verify(str(record["body"]), {name: str(value) for name, value in headers.items()})

    def read_webhook_ids(self, records: list[dict[str, object]]) -> set[str]:
        return {str(self.documents.read_value(record, "headers", "webhook-id")) for record in records}
