"""Fork e2e scenario for an account's own server, run by
``polygon_fork_flow.py`` after its own and alone with ``--scenario scenario_merchant_operations``:

- ``GET /rates``, signed out: every coin of the fork chain priced in USD and EUR, USDC at exactly 1 (the peg rule),
  with a 30-second public cache header.
- A fresh account makes an API token and sets a webhook on /settings; its token makes a USDC invoice and pays it on
  the fork until it is paid and swept, then an invoice whose note starts with ``=``.
- ``GET /invoices/export.csv`` by the token and by the session cookie: the same CSV, the documented header, the
  invoice's ``invoice``, ``payment`` and ``sweep`` rows with exact amounts and the payer; a formula note neutralised
  (``'=``); a creation window in the future gives the header alone. The payment's ``asset_price_usd`` is 1 or blank:
  anvil's block clock trails the wall clock, so on the fork no quote is live at the block's time and the credit took
  the feed price of the moment, which nothing stores.
- "Send test event" for ``webhook.test``, every invoice event type and every customer address event type
  (``deposit_address.*``): each arrives signed under the account's secret (Standard Webhooks),
  ``webhook-id`` ``test_...``, the body's ``"is_test": true``, the sample invoice or customer address in that type's
  state; the real ``invoice.paid`` carries no ``is_test`` key; an unknown type is 400; the sample ids read 404.
- A customer address made for ``customer-77`` and paid 5 USDC, for the docs' customer address examples
  (static_deposit_address_scenarios.py makes the requests).
- The developer docs' example responses (frontend/src/pages/developer_docs/developer_docs_responses.json) are
  captured from this run and anonymised (the fork's chain, URLs, addresses, hashes, ids and times replaced); the run
  fails when their shape (every key path and value type) differs from the committed file, so the docs cannot drift
  silently. ``PAY_E2E_WRITE_DOCS_RESPONSES=1`` writes the new capture over the committed file instead; either way the
  capture is kept in the scratch folder.
"""

import csv
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import io
import re
import secrets

from docs_responses import DocsResponses
from eth_account import Account
from fork_stack import ForkStack, MerchantAccount
import httpx
from json_documents import JSONDocuments
from static_deposit_address_scenarios import StaticDepositAddresses

INVOICE_EXPORT_COLUMNS = [
    "row_kind", "occurred_at", "invoice_id", "invoice_created_at", "order_id", "invoice_status",
    "is_partial_payment_accepted", "has_late_payment", "note", "price_currency", "price_amount", "chain_id",
    "asset_symbol", "amount_due", "amount_received", "destination_address", "deposit_address", "paid_at",
    "payment_link_id", "row_status", "row_asset_symbol", "row_amount", "asset_price_usd",
    "transaction_hash", "block_number",
    "from_address", "to_address",
]  # fmt: skip
# A spreadsheet would run it (a full-width = up front, a plain one after a ';' separator): the export writes a ' before
# each (OWASP CSV injection).
FORMULA_NOTE = "\uff1d1+1 e2e;=2+2"
NEUTRALIZED_FORMULA_NOTE = "'\uff1d1+1 e2e;'=2+2"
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
# The docs show the first events of the token's event page, as they show the first CSV rows.
DOCUMENTED_EVENT_COUNT = 2


class InvoiceExportCheck:
    """``GET /invoices/export.csv`` of an account with one paid USDC invoice and one whose note is ``FORMULA_NOTE``."""

    def __init__(self, stack: ForkStack, *, bearer_headers: dict[str, str]) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.documents = JSONDocuments()
        self.bearer_headers = bearer_headers
        self.url = f"{stack.api.url}/invoices/export.csv"

    async def check(
        self, paid_invoice: dict[str, object], *, session_headers: dict[str, str], payer_address: str
    ) -> str:
        """The CSV by token and by session, its header and the paid invoice's rows; returns the token's CSV."""
        csv_text = await self.read_csv_by_token_and_session(session_headers)
        header, rows = self.read_rows(csv_text)
        self.checks.require(header == INVOICE_EXPORT_COLUMNS, message=f"CSV header {header}")
        self.check_paid_invoice_rows(rows, invoice=paid_invoice, payer_address=payer_address)
        self.check_formula_invoice_row(rows, paid_invoice_id=str(paid_invoice["id"]))
        await self.check_empty_window()
        return csv_text

    async def read_csv_by_token_and_session(self, session_headers: dict[str, str]) -> str:
        token_reply = await self.stack.http_client.get(self.url, headers=self.bearer_headers)
        self.checks.require(
            token_reply.status_code == 200,
            message=f"export by token: {token_reply.status_code} {token_reply.text[:200]}",
        )
        self.checks.require(
            token_reply.headers["content-type"].startswith("text/csv"),
            message=f"export content-type {token_reply.headers['content-type']}",
        )
        self.checks.require(
            "attachment" in token_reply.headers["content-disposition"], message="export is not an attachment"
        )
        session_reply = await self.stack.http_client.get(self.url, headers=session_headers)
        self.checks.require(session_reply.status_code == 200, message=f"export by session: {session_reply.status_code}")
        self.checks.require(
            session_reply.text == token_reply.text, message="the session's CSV differs from the token's"
        )
        return token_reply.text

    def read_rows(self, csv_text: str) -> tuple[list[str], list[dict[str, str]]]:
        """The header's column names, and each row under it by those names."""
        column_names, *rows = csv.reader(io.StringIO(csv_text, newline=""))
        return column_names, [dict(zip(column_names, row, strict=True)) for row in rows]

    def check_paid_invoice_rows(
        self, rows: list[dict[str, str]], *, invoice: dict[str, object], payer_address: str
    ) -> None:
        rows_by_kind: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            if row["invoice_id"] == invoice["id"]:
                rows_by_kind.setdefault(row["row_kind"], []).append(row)
        self.checks.require(
            sorted(rows_by_kind) == ["invoice", "payment", "sweep"], message=f"row kinds {sorted(rows_by_kind)}"
        )
        invoice_row = rows_by_kind["invoice"][0]
        self.checks.require(
            invoice_row["invoice_status"] == "paid"
            and invoice_row["amount_due"] == invoice["amount_due"]
            and invoice_row["amount_received"] == invoice["amount_received"]
            and invoice_row["price_amount"] == "5.00"
            and invoice_row["price_currency"] == "USD"
            and invoice_row["chain_id"] == self.stack.chain.network.chain_key
            and invoice_row["asset_symbol"] == "USDC"
            and invoice_row["order_id"] == invoice["order_id"]
            and invoice_row["note"] == invoice["note"]
            and invoice_row["paid_at"].endswith("Z")
            and invoice_row["occurred_at"] == invoice_row["invoice_created_at"],
            message=f"invoice row {invoice_row}",
        )
        payment_row = rows_by_kind["payment"][0]
        payment = self.documents.read_object(invoice, "payments", 0)
        self.checks.require(
            payment_row["row_status"] == "final"
            and payment_row["row_asset_symbol"] == "USDC"
            and payment_row["row_amount"] == invoice["amount_due"]
            and payment_row["from_address"] == payer_address
            and payment_row["to_address"] == invoice["deposit_address"]
            and payment_row["transaction_hash"] == payment["transaction_hash"]
            and payment_row["block_number"] == str(payment["block_number"])
            and payment_row["asset_price_usd"] in {"1", ""}
            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", payment_row["occurred_at"]) is not None,
            message=f"payment row {payment_row}",
        )
        sweep_row = rows_by_kind["sweep"][0]
        self.checks.require(
            sweep_row["row_status"] == "final"
            and sweep_row["row_amount"] == invoice["amount_due"]
            and sweep_row["to_address"] == invoice["destination_address"]
            and sweep_row["from_address"] == invoice["deposit_address"],
            message=f"sweep row {sweep_row}",
        )

    def check_formula_invoice_row(self, rows: list[dict[str, str]], *, paid_invoice_id: str) -> None:
        other_invoice_rows = [
            row for row in rows if row["row_kind"] == "invoice" and row["invoice_id"] != paid_invoice_id
        ]
        formula_notes = [row["note"] for row in other_invoice_rows]
        self.checks.require(
            formula_notes == [NEUTRALIZED_FORMULA_NOTE], message=f"formula note exported as {formula_notes}"
        )
        # Its payer has picked no coin yet: the price is known, the network and the coin are blank.
        self.checks.require(
            other_invoice_rows[0]["price_amount"] == "1.00"
            and other_invoice_rows[0]["chain_id"] == ""
            and other_invoice_rows[0]["asset_symbol"] == "",
            message=f"unpicked invoice row {other_invoice_rows[0]}",
        )

    async def check_empty_window(self) -> None:
        """Invoices made from tomorrow on: the header alone."""
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        empty_reply = await self.stack.http_client.get(
            self.url, params={"created_from": future}, headers=self.bearer_headers
        )
        self.checks.require(
            empty_reply.status_code == 200 and self.read_rows(empty_reply.text)[1] == [],
            message=f"export from tomorrow: {empty_reply.status_code} {empty_reply.text[:200]}",
        )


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
        if (data := self.documents.read_object(self.webhook_receiver.read_body(record), "data")).get("invoice") is None:
            return None
        return str(self.documents.read_value(data, "invoice", "id"))

    def read_signed_sample_bodies(
        self, records: list[dict[str, object]], *, real_invoice_id: str
    ) -> dict[str, dict[str, object]]:
        self.webhook_receiver.check_signatures(records, webhook_secret=self.merchant.webhook_secret)
        sample_bodies: dict[str, dict[str, object]] = {}
        for record in records:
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


class MerchantDocsRequests:
    """Sends the documented requests the scenario has not made yet, as the docs' examples send them, with an account's
    token, and keeps the answers."""

    def __init__(self, stack: ForkStack, *, bearer_headers: dict[str, str]) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.http_client = stack.http_client
        self.bearer_headers = bearer_headers
        self.url = stack.api.url
        self.chain_key = stack.chain.network.chain_key

    async def capture_invoice_requests(self, paid_invoice: dict[str, object]) -> dict[str, object]:
        """A minimal invoice, its coin picked, the paid order found again and the networks."""
        minimal_reply = await self.post_five_dollar_invoice()
        self.checks.require(
            minimal_reply.status_code == 201,
            message=f"docs create: {minimal_reply.status_code} {minimal_reply.text[:200]}",
        )
        minimal_invoice = minimal_reply.json()
        self.checks.require(
            minimal_invoice["status"] == "awaiting_asset" or minimal_invoice["asset"] is not None,
            message=f"docs create status {minimal_invoice['status']}",
        )
        self.checks.require(
            (minimal_invoice["chain"] is None) == (minimal_invoice["asset"] is None),
            message=f"docs create names {minimal_invoice['chain']} with coin {minimal_invoice['asset']}",
        )
        chosen_reply = await self.stack.api.send_respecting_rate_limit(
            f"{self.url}/public/invoices/{minimal_invoice['id']}/payment-option",
            method="POST",
            json={"chain_id": self.chain_key, "asset_symbol": "USDC"},
        )
        self.checks.require(
            chosen_reply.status_code == 200,
            message=f"docs choose option: {chosen_reply.status_code} {chosen_reply.text[:200]}",
        )
        order_reply = await self.http_client.get(
            f"{self.url}/invoices", params={"order_id": str(paid_invoice["order_id"])}, headers=self.bearer_headers
        )
        prefix_reply = await self.http_client.get(
            f"{self.url}/invoices",
            params={"order_id_prefix": "customer-77:", "status": "paid"},
            headers=self.bearer_headers,
        )
        self.checks.require(
            [item["id"] for item in prefix_reply.json()["items"]] == [paid_invoice["id"]],
            message=f"order_id_prefix found {[item['id'] for item in prefix_reply.json()['items']]}",
        )
        return {
            "create_invoice": minimal_invoice,
            "choose_payment_option": chosen_reply.json(),
            "find_order": order_reply.json(),
            "list_customer_invoices": prefix_reply.json(),
            "list_chains": (await self.http_client.get(f"{self.url}/chains")).json(),
        }

    async def capture_merchant_route_requests(self, *, expired_order_id: str, shop_order_id: str) -> dict[str, object]:
        """The token's merchant routes as the docs' examples send them: cancel, replace an expired order,
        shop links with a per-invoice callback, the event list and a quantity link made and closed."""
        return {
            "cancel_invoice": await self.cancel_invoice(),
            "replace_expired_order": await self.replace_expired_order(expired_order_id),
            "shop_links_and_callback": await self.create_shop_invoice(shop_order_id),
            "list_invoice_events": await self.read_event_page(),
            **await self.create_and_close_payment_link(),
        }

    async def post_five_dollar_invoice(self, **fields: object) -> httpx.Response:
        """The answer to a new 5 USD invoice. ``fields`` are the request's other fields by their own names."""
        return await self.http_client.post(
            f"{self.url}/invoices",
            json={"price": {"amount": "5", "currency": "USD"}, **fields},
            headers=self.bearer_headers,
        )

    async def cancel_invoice(self) -> dict[str, object]:
        cancel_reply = await self.post_five_dollar_invoice()
        self.checks.require(
            cancel_reply.status_code == 201,
            message=f"docs cancel create: {cancel_reply.status_code} {cancel_reply.text[:200]}",
        )
        cancelled_reply = await self.http_client.post(
            f"{self.url}/invoices/{cancel_reply.json()['id']}/cancel", headers=self.bearer_headers
        )
        self.checks.require(
            cancelled_reply.status_code == 200 and cancelled_reply.json()["status"] == "cancelled",
            message=f"docs cancel: {cancelled_reply.status_code} {cancelled_reply.text[:200]}",
        )
        return cancelled_reply.json()

    async def replace_expired_order(self, order_id: str) -> dict[str, object]:
        expired_reply = await self.post_five_dollar_invoice(order_id=order_id)
        self.checks.require(
            expired_reply.status_code == 201, message=f"docs expired order create: {expired_reply.status_code}"
        )
        expired_invoice_id = str(expired_reply.json()["id"])
        await self.stack.database.expire_invoice_now(expired_invoice_id, signed_out=True)
        replacing_reply = await self.post_five_dollar_invoice(order_id=order_id, replace_expired=True)
        self.checks.require(
            replacing_reply.status_code == 201 and replacing_reply.json()["replaces_invoice_id"] == expired_invoice_id,
            message=f"docs replace: {replacing_reply.status_code} {replacing_reply.text[:200]}",
        )
        return replacing_reply.json()

    async def create_shop_invoice(self, order_id: str) -> dict[str, object]:
        callback_url = "https://shop.example/pay-events"
        shop_reply = await self.post_five_dollar_invoice(
            order_id=order_id,
            return_url="https://shop.example/cart",
            success_url="https://shop.example/thanks",
            callback_url=callback_url,
        )
        self.checks.require(
            shop_reply.status_code == 201 and shop_reply.json()["callback_url"] == callback_url,
            message=f"docs shop links: {shop_reply.status_code} {shop_reply.text[:200]}",
        )
        return shop_reply.json()

    async def read_event_page(self) -> dict[str, object]:
        """The first documented events. The event list and the invoice list are also read two items at a time."""
        events_reply = await self.http_client.get(
            f"{self.url}/events", params={"limit": "50"}, headers=self.bearer_headers
        )
        self.checks.require(
            events_reply.status_code == 200,
            message=f"docs events: {events_reply.status_code} {events_reply.text[:200]}",
        )
        event_page = events_reply.json()
        invoices_reply = await self.http_client.get(f"{self.url}/invoices", headers=self.bearer_headers)
        for path, first_items in (("/events", event_page["items"]), ("/invoices", invoices_reply.json()["items"])):
            paged_items = await self.stack.api.read_list_pages(path, headers=self.bearer_headers, limit=2, page_count=2)
            self.checks.require(
                [item["id"] for item in paged_items] == [item["id"] for item in first_items[:4]]
                and len(paged_items) == 4,
                message=f"{path} two at a time: {[item['id'] for item in paged_items]}",
            )
        return {**event_page, "items": event_page["items"][:DOCUMENTED_EVENT_COUNT]}

    async def create_and_close_payment_link(self) -> dict[str, object]:
        link_reply = await self.http_client.post(
            f"{self.url}/payment-links",
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {self.chain_key: ["USDC", "POL"]},
                "quantity": 10,
            },
            headers=self.bearer_headers,
        )
        self.checks.require(
            link_reply.status_code == 201, message=f"docs link create: {link_reply.status_code} {link_reply.text[:200]}"
        )
        closed_link_reply = await self.http_client.post(
            f"{self.url}/payment-links/{link_reply.json()['id']}/close", headers=self.bearer_headers
        )
        self.checks.require(
            closed_link_reply.status_code == 200, message=f"docs link close: {closed_link_reply.status_code}"
        )
        return {"create_payment_link": link_reply.json(), "close_payment_link": closed_link_reply.json()}


class MerchantOperationsScenarios:
    """The scenario of an account's own server."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.documents = JSONDocuments()
        self.payer = stack.accounts.create()

    async def scenario_merchant_operations(self) -> dict[str, object]:
        """Rates, the CSV export, sample webhook events and the docs' example responses, on a fresh account."""
        payout_address = Account.create().address
        rates = await self.check_rates()
        await self.stack.webhook_receiver.start(receiver_environment={})
        try:
            merchant = await self.stack.sign_up_merchant(payout_address)
            bearer_headers = merchant.bearer_headers
            order_id = f"customer-77:order-{secrets.token_hex(4)}"
            paid_invoice = await self.create_paid_invoice(order_id, bearer_headers=bearer_headers)
            invoice_id = str(paid_invoice["id"])
            # Made after the paid one, so the docs' first CSV lines stay that invoice's; its note is a formula.
            formula_reply = await self.stack.http_client.post(
                f"{self.stack.api.url}/invoices",
                json={"price": {"amount": "1", "currency": "USD"}, "note": FORMULA_NOTE},
                headers=bearer_headers,
            )
            self.checks.require(
                formula_reply.status_code == 201, message=f"formula note invoice: {formula_reply.status_code}"
            )
            csv_text = await InvoiceExportCheck(self.stack, bearer_headers=bearer_headers).check(
                paid_invoice, session_headers=merchant.session_headers, payer_address=self.payer.address
            )
            sample_events = SampleWebhookEvents(self.stack, merchant=merchant)
            test_delivery = await sample_events.send()
            sample_bodies = await sample_events.check_deliveries(invoice_id)
            expired_order_id = f"order-{secrets.token_hex(4)}"
            shop_order_id = f"order-{secrets.token_hex(4)}"
            docs_requests = MerchantDocsRequests(self.stack, bearer_headers=bearer_headers)
            captured: dict[str, object] = {
                **await docs_requests.capture_invoice_requests(paid_invoice),
                **await docs_requests.capture_merchant_route_requests(
                    expired_order_id=expired_order_id, shop_order_id=shop_order_id
                ),
                **await StaticDepositAddresses(self.stack, bearer_headers=bearer_headers).capture_docs_requests(
                    payer_address=self.payer.address
                ),
                "read_invoice": paid_invoice,
                "list_rates": rates,
                "invoice_export_csv": "".join(csv_text.splitlines(keepends=True)[:4]),
                "test_webhook_event": test_delivery,
                "webhook_events": {event_type: sample_bodies[event_type] for event_type in SAMPLE_EVENT_TYPES},
            }
            docs_responses_path = DocsResponses(self.stack).write(
                captured=captured,
                order_ids={
                    order_id: "customer-77:order-1042",
                    expired_order_id: "order-1042",
                    shop_order_id: "order-1043",
                },
            )
            if len(await self.stack.webhook_receiver.read_records()) < len(SAMPLE_EVENT_TYPES) + 1:
                raise AssertionError("the receiver lost deliveries")
            return {
                "invoice_id": invoice_id,
                "csv_rows": len(csv_text.splitlines()) - 1,
                "sample_event_types": sorted(sample_bodies),
                "docs_responses": str(docs_responses_path),
            }
        finally:
            await self.stack.webhook_receiver.stop()

    async def check_rates(self) -> dict[str, object]:
        chain_key = self.stack.chain.network.chain_key
        reply = await self.stack.http_client.get(f"{self.stack.api.url}/rates")
        self.checks.require(reply.status_code == 200, message=f"GET /rates: {reply.status_code} {reply.text[:200]}")
        self.checks.require(
            reply.headers.get("cache-control") == "public, max-age=10",
            message=f"GET /rates cache-control: {reply.headers.get('cache-control')}",
        )
        rates = reply.json()["items"]
        fork_rates = {rate["asset_symbol"]: rate for rate in rates if rate["chain_id"] == chain_key}
        fork_asset_symbols = [asset["symbol"] for asset in self.stack.chains.tables[chain_key]["assets"]]
        self.checks.require(
            sorted(fork_rates) == sorted(fork_asset_symbols), message=f"GET /rates listed {sorted(fork_rates)}"
        )
        self.checks.require(
            fork_rates["USDC"]["usd"] == "1",
            message=f"USDC at {fork_rates['USDC']['usd']} USD, expected exactly 1 (the peg)",
        )
        for symbol, rate in fork_rates.items():
            self.checks.require(
                rate["usd"] is not None and Decimal(rate["usd"]) > 0 and Decimal(rate["eur"]) > 0,
                message=f"{symbol}: usd {rate['usd']} eur {rate['eur']}",
            )
        return reply.json()

    async def create_paid_invoice(self, order_id: str, *, bearer_headers: dict[str, str]) -> dict[str, object]:
        """A 5 USD invoice made by the account's token and paid in USDC on the fork, once it is swept."""
        chain = self.stack.chain
        create_reply = await self.stack.http_client.post(
            f"{self.stack.api.url}/invoices",
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {chain.network.chain_key: ["USDC"]},
                "order_id": order_id,
                "note": "Premium plan, 1 month",
                "metadata": {"customer_id": 77},
            },
            headers=bearer_headers,
        )
        self.checks.require(
            create_reply.status_code == 201, message=f"create: {create_reply.status_code} {create_reply.text[:200]}"
        )
        invoice = create_reply.json()
        # 5 USDC for the invoice, 5 for the docs' customer address.
        await chain.fund_with_usdc(self.payer.address, base_units=10 * chain.network.usdc_base_units)
        amount_base_units = chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        await chain.pay_usdc(str(invoice["deposit_address"]), sender=self.payer.address, base_units=amount_base_units)
        return await self.stack.api.wait_for_invoice(
            str(invoice["id"]),
            description="paid and swept",
            condition=self.stack.api.is_paid_and_swept,
            headers=bearer_headers,
        )
