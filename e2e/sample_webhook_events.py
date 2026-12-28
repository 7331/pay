"""The sample events of "Send test event", for merchant_operations_scenarios.py."""

from fork_stack import ForkStack, MerchantAccount
from json_documents import JSONDocuments
from webhook_signature_check import WebhookSignatureCheck

SAMPLE_EVENT_TYPES = [
    "webhook.test", "invoice.payment_detected", "invoice.underpaid", "invoice.paid", "invoice.overpaid",
    "invoice.expired", "invoice.cancelled", "invoice.swept", "invoice.sweep_failed", "invoice.late_payment",
    "invoice.stray_payment", "schedule.invoice_created", "deposit_address.payment_received",
    "deposit_address.stray_payment", "deposit_address.swept", "deposit_address.sweep_failed",
]  # fmt: skip
# The status each sample invoice is in after its event (backend/app/payments/account_webhooks/sample_webhook_events.py).
SAMPLE_STATUS_BY_EVENT_TYPE = {
    "invoice.payment_detected": "confirming", "invoice.underpaid": "underpaid", "invoice.paid": "paid",
    "invoice.overpaid": "overpaid", "invoice.expired": "expired", "invoice.cancelled": "cancelled",
    "invoice.swept": "paid", "invoice.sweep_failed": "paid", "invoice.late_payment": "expired",
    "invoice.stray_payment": "awaiting_payment", "schedule.invoice_created": "awaiting_payment",
}  # fmt: skip


class SampleWebhookEvents:
    """Asks for a sample of every event type on one account and checks what its webhook gets."""

    def __init__(self, stack: ForkStack, *, merchant: MerchantAccount) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.webhook_receiver = stack.webhook_receiver
        self.merchant = merchant
        self.documents = JSONDocuments()

    async def send(self) -> dict[str, object]:
        """Every sample event type, then an unknown one (400); returns the first delivery view."""
        url = f"{self.stack.api.url}/account/webhook/test-events"
        first_delivery: dict[str, object] = {}
        for event_type in SAMPLE_EVENT_TYPES:
            reply = await self.stack.api.send_respecting_rate_limit(
                url, method="POST", json={"event_type": event_type}, headers=self.merchant.session_headers
            )
            self.checks.require(
                reply.status_code == 202, message=f"test event {event_type}: {reply.status_code} {reply.text[:200]}"
            )
            first_delivery = first_delivery or reply.json()
        unknown_reply = await self.stack.api.send_respecting_rate_limit(
            url, method="POST", json={"event_type": "invoice.unknown"}, headers=self.merchant.session_headers
        )
        self.checks.require(
            unknown_reply.status_code == 400, message=f"unknown test event type: {unknown_reply.status_code}"
        )
        return first_delivery

    async def check_deliveries(self, real_invoice_id: str) -> dict[str, dict[str, object]]:
        """Each sample arrives signed and marked as a test; the real ``invoice.paid`` is not marked. Returns the sample
        bodies by type."""
        records = await self.webhook_receiver.wait_for_records(
            description="every sample event and the real invoice.paid",
            condition=lambda records: (
                self.count_test_records(records) >= len(SAMPLE_EVENT_TYPES)
                and any(self.read_record_invoice_id(record) == real_invoice_id for record in records)
            ),
        )
        sample_bodies = self.read_signed_sample_bodies(records, real_invoice_id=real_invoice_id)
        self.checks.require(
            sorted(sample_bodies) == sorted(SAMPLE_EVENT_TYPES), message=f"samples received: {sorted(sample_bodies)}"
        )
        self.checks.require(
            sample_bodies["webhook.test"]["data"] == {"message": "A test event from pay-7331."},
            message=f"webhook.test data {sample_bodies['webhook.test']['data']}",
        )
        await self.check_invoice_samples(sample_bodies)
        await self.check_customer_address_samples(sample_bodies)
        return sample_bodies

    def count_test_records(self, records: list[dict[str, object]]) -> int:
        return sum(1 for record in records if self.webhook_receiver.read_body(record).get("is_test"))

    def read_record_invoice_id(self, record: dict[str, object]) -> str | None:
        """The id of the invoice in the delivery's ``data``; None for an event about something else."""
        data = self.documents.read_object(self.webhook_receiver.read_body(record), "data")
        if data.get("invoice") is None:
            return None
        return str(self.documents.read_value(data, "invoice", "id"))

    def read_signed_sample_bodies(
        self, records: list[dict[str, object]], *, real_invoice_id: str
    ) -> dict[str, dict[str, object]]:
        signature_check = WebhookSignatureCheck(self.merchant.webhook_secret)
        sample_bodies: dict[str, dict[str, object]] = {}
        for record in records:
            signature_check.verify(record)
            body = self.webhook_receiver.read_body(record)
            webhook_id = str(self.documents.read_value(record, "headers", "webhook-id"))
            if self.read_record_invoice_id(record) == real_invoice_id:
                data = self.documents.read_object(body, "data")
                self.checks.require(set(data) == {"invoice"}, message=f"the real {body['type']} holds {sorted(data)}")
                self.checks.require(
                    "is_test" not in body and not webhook_id.startswith("test_"),
                    message=f"the real {body['type']} is marked as a test",
                )
                continue
            self.checks.require(
                body.get("is_test") is True and webhook_id.startswith("test_"),
                message=f"sample {body['type']}: is_test {body.get('is_test')}, webhook-id {webhook_id}",
            )
            sample_bodies[self.webhook_receiver.read_record_type(record)] = body
        return sample_bodies

    async def check_invoice_samples(self, sample_bodies: dict[str, dict[str, object]]) -> None:
        for event_type, expected_status in SAMPLE_STATUS_BY_EVENT_TYPE.items():
            data = self.documents.read_object(sample_bodies, event_type, "data")
            self.checks.require(set(data) == {"invoice"}, message=f"sample {event_type} holds {sorted(data)}")
            sample_invoice = self.documents.read_object(data, "invoice")
            self.checks.require(
                sample_invoice["status"] == expected_status
                and self.documents.read_value(sample_invoice, "metadata", "test") is True
                and str(sample_invoice["id"]).startswith("inv_Test"),
                message=f"sample {event_type}: {sample_invoice['status']} {sample_invoice['id']}",
            )
        # As a real paid invoice: its payment URI asks for nothing more. A late payment lists no payment row of its own,
        # only the sweep the rescan asked for.
        paid_sample = self.documents.read_object(sample_bodies, "invoice.paid", "data", "invoice")
        self.checks.require(
            str(paid_sample["payment_uri"]).endswith("&uint256=0") and paid_sample["amount_remaining"] == "0",
            message=f"paid sample payment_uri {paid_sample['payment_uri']}",
        )
        late_sample = self.documents.read_object(sample_bodies, "invoice.late_payment", "data", "invoice")
        self.checks.require(
            late_sample["has_late_payment"] is True
            and late_sample["payments"] == []
            and late_sample["sweeps"]
            == [{"transaction_hash": None, "asset_symbol": None, "amount": None, "status": "pending"}],
            message=f"late payment sample {late_sample['payments']} {late_sample['sweeps']}",
        )
        sample_read = await self.stack.http_client.get(
            f"{self.stack.api.url}/invoices/{paid_sample['id']}", headers=self.merchant.bearer_headers
        )
        self.checks.require(
            sample_read.status_code == 404, message=f"the sample invoice read {sample_read.status_code}, expected 404"
        )

    async def check_customer_address_samples(self, sample_bodies: dict[str, dict[str, object]]) -> None:
        """A customer address sample: the address and the payment or sweep, as the real event's data."""
        payment_sample = self.documents.read_object(sample_bodies, "deposit_address.payment_received", "data")
        stray_sample = self.documents.read_object(sample_bodies, "deposit_address.stray_payment", "data")
        failed_sample = self.documents.read_object(sample_bodies, "deposit_address.sweep_failed", "data")
        sample_address = self.documents.read_object(payment_sample, "deposit_address")
        self.checks.require(
            str(sample_address["id"]).startswith("sda_Test")
            and self.documents.read_value(payment_sample, "payment", "is_credited") is True
            and self.documents.read_value(stray_sample, "payment", "uncredited_reason") == "wrong_coin"
            and self.documents.read_value(failed_sample, "sweep", "status") == "failed"
            and self.documents.read_value(failed_sample, "deposit_address", "is_sweep_blocked") is True,
            message=f"customer address samples: {payment_sample} {stray_sample} {failed_sample}",
        )
        sample_address_read = await self.stack.http_client.get(
            f"{self.stack.api.url}/deposit-addresses/{sample_address['id']}", headers=self.merchant.bearer_headers
        )
        self.checks.require(
            sample_address_read.status_code == 404,
            message=f"the sample customer address read {sample_address_read.status_code}, expected 404",
        )
