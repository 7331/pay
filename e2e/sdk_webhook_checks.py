"""What the Python SDK's ``WebhookVerifier`` makes of real deliveries, for python_sdk_flow.py."""

import base64
import secrets

from fork_stack import ForkStack, MerchantAccount
from json_documents import JSONDocuments
from pay_7331.invoices.invoice_checker import InvoiceChecker
from pay_7331.models import WebhookEvent
from pay_7331.webhook_verifier import WebhookVerifier


class SDKWebhookChecks:
    """Gives the SDK the deliveries of one account as the receiver got them: the body's exact bytes and its headers."""

    def __init__(self, stack: ForkStack, *, merchant: MerchantAccount) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.webhook_receiver = stack.webhook_receiver
        self.merchant = merchant
        self.documents = JSONDocuments()

    async def check_paid_deliveries(self, invoice_id: str, *, callback_path: str) -> dict[str, object]:
        """``invoice.paid`` at the account webhook and at the invoice's callback, each verified by the SDK at once (the
        5-minute window), parsed as the invoice, not a test."""

        def select_this_invoice_paid(records: list[dict[str, object]]) -> list[dict[str, object]]:
            return [
                record
                for record in self.webhook_receiver.select_records(records, event_type="invoice.paid")
                if self.documents.read_value(self.webhook_receiver.read_body(record), "data", "invoice", "id")
                == invoice_id
            ]

        records = await self.webhook_receiver.wait_for_records(
            description="invoice.paid at the webhook and the callback",
            condition=lambda records: (
                {str(record["path"]) for record in select_this_invoice_paid(records)}
                >= {self.webhook_receiver.path, callback_path}
            ),
        )
        paid_records = select_this_invoice_paid(records)
        for record in paid_records:
            event = self.verify_record(record, accept_tests=False)
            paid_invoice = event.invoice
            self.checks.require(
                not event.is_test
                and not event.id.startswith("test_")
                and paid_invoice is not None
                and paid_invoice.id == invoice_id
                and InvoiceChecker().is_paid(paid_invoice),
                message=f"real delivery parsed as {event.type} is_test={event.is_test} "
                f"invoice={paid_invoice and paid_invoice.id}",
            )
        self.check_forgeries_are_rejected(paid_records[0])
        return {"paid_deliveries_verified": sorted(str(record["path"]) for record in paid_records)}

    async def check_test_delivery(self) -> str:
        """ "Send test event" for ``invoice.paid`` (a session route, not the SDK's): the SDK verifies it, marks it a
        test, and refuses it unless tests are accepted. Returns the sample invoice's id."""
        reply = await self.stack.http_client.post(
            f"{self.stack.api.url}/account/webhook/test-events",
            json={"event_type": "invoice.paid"},
            headers=self.merchant.session_headers,
        )
        self.checks.require(reply.status_code == 202, message=f"test event: {reply.status_code} {reply.text[:200]}")
        records = await self.webhook_receiver.wait_for_records(
            description="the test delivery", condition=lambda records: bool(self.select_test_records(records))
        )
        test_record = self.select_test_records(records)[0]
        event = self.verify_record(test_record, accept_tests=True)
        sample_invoice = event.invoice
        self.checks.require(
            event.is_test and event.id.startswith("test_") and sample_invoice is not None,
            message=f"test delivery parsed as is_test={event.is_test} id={event.id}",
        )
        self.checks.require(
            self.is_rejected(test_record, accept_tests=False), message="a test delivery passed with accept_tests=False"
        )
        return str(sample_invoice.id if sample_invoice else "")

    def select_test_records(self, records: list[dict[str, object]]) -> list[dict[str, object]]:
        return [record for record in records if self.webhook_receiver.read_body(record).get("is_test") is True]

    def check_forgeries_are_rejected(self, record: dict[str, object]) -> None:
        """A changed body and another secret are both refused."""
        tampered_record = {**record, "body": f"{record['body']} "}
        other_secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
        self.checks.require(
            self.is_rejected(tampered_record, accept_tests=True)
            and self.is_rejected(record, accept_tests=True, webhook_secret=other_secret),
            message="WebhookVerifier accepted a tampered body or a wrong secret",
        )

    def is_rejected(self, record: dict[str, object], *, accept_tests: bool, webhook_secret: str | None = None) -> bool:
        try:
            self.verify_record(record, accept_tests=accept_tests, webhook_secret=webhook_secret)
        except ValueError:
            return True
        return False

    def verify_record(
        self, record: dict[str, object], *, accept_tests: bool, webhook_secret: str | None = None
    ) -> WebhookEvent:
        """The SDK's check under the account's secret unless another is given."""
        return WebhookVerifier(webhook_secret or self.merchant.webhook_secret).verify(
            str(record["body"]).encode(), headers=self.read_record_headers(record), accept_tests=accept_tests
        )

    def read_record_headers(self, record: dict[str, object]) -> dict[str, str]:
        match record["headers"]:
            case dict() as record_headers:
                return {str(name): str(value) for name, value in record_headers.items()}
        raise AssertionError("a receiver record without headers")
