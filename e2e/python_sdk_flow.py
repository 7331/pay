"""Fork e2e of the Python SDK (sdk/python/), run by hand when the SDK or the API routes it calls change:

    uv run --project backend --with-editable sdk/python python e2e/python_sdk_flow.py [--scratch-folder DIR] [--keep-stack]

On its own fork stack (e2e/fork_stack.py; ``PAY_E2E_STACK_NAME`` and the port variables keep it apart from others) a
fresh account makes an API token and a webhook on /settings (``ForkStack.sign_up_merchant``), then the SDK
alone, ``PayClient`` and ``AsyncPayClient`` both:

- reads ``/chains`` and ``/rates`` typed (USDC at exactly 1);
- creates a 5 USD USDC invoice with ``order_id``, ``metadata``, ``return_url``, ``success_url`` and ``callback_url``,
  reads it, finds it by ``order_id`` (sync and async), and gets the same invoice back from a repeated create;
- pays it on the fork and waits (async) until it is paid and swept; ``WebhookVerifier`` accepts the real
  ``invoice.paid`` delivery at the webhook and at the callback, and raises on a tampered body and a wrong secret;
- exports the CSV with both clients (the same bytes, the invoice's rows present);
- creates, lists, reads and closes a payment link; creates a deposit address twice (one address), reads it and lists it
  by prefix; creates, pauses, resumes and cancels a schedule that starts tomorrow;
- lists the token's events (sync page, async iteration) with the invoice's ``invoice.paid`` parsed as an ``Invoice``;
- verifies a "Send test event" delivery (``is_test``, an error unless tests are accepted), and gets
  a 404 for an unknown invoice (both clients) and a 401 for a bad token.

The log and results go to the scratch folder; the stack is removed at the end unless ``--keep-stack``.
"""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import secrets
import sys
import time

from eth_account import Account
from flow_checks import FlowChecks
from flow_command import FlowCommand, Scenarios
from fork_stack import ForkStack, MerchantAccount
from gateway_api import SCENARIO_TIMEOUT_SECONDS
import httpx
from json_documents import JSONDocuments
from pay_7331.async_client import AsyncPayClient
from pay_7331.client import PayClient
from pay_7331.invoice_checker import InvoiceChecker
from pay_7331.models import Invoice, WebhookEvent
from pay_7331.webhook_verifier import WebhookVerifier
import uvloop

# A well-formed invoice id no account has (``inv_`` and 22 base58 characters).
UNKNOWN_INVOICE_ID = "inv_" + "1" * 22
SDK_TIMEOUT_SECONDS = 60


class SyncSDKClientChecks:
    """Drives one account through the sync client, which blocks on purpose: it is what the flow tests, and nothing else
    has to run meanwhile."""

    def __init__(self, client: PayClient, *, chain_key: str) -> None:
        self.client = client
        self.chain_key = chain_key
        self.usdc_on_fork = {chain_key: ["USDC"]}
        self.checks = FlowChecks()

    def check_chains_and_rates(self) -> None:
        chains = self.client.chains.list().items
        self.checks.require(
            any(chain.id == self.chain_key and chain.assets for chain in chains),
            message="chains.list: no fork chain",
        )
        usdc_rates = [
            rate
            for rate in self.client.rates.list().items
            if (rate.chain_id, rate.asset_symbol) == (self.chain_key, "USDC")
        ]
        self.checks.require([rate.usd for rate in usdc_rates] == [Decimal(1)], message=f"USDC rate {usdc_rates}")

    def create_order_invoice(self, order_id: str, *, callback_url: str) -> Invoice:
        return self.client.invoices.create(
            price={"amount": "5", "currency": "USD"},
            accepted_assets=self.usdc_on_fork,
            order_id=order_id,
            note="SDK e2e",
            metadata={"customer_id": 77},
            return_url="https://shop.example/cart",
            success_url="https://shop.example/thanks",
            callback_url=callback_url,
        )

    def check_order_invoice(self, order_id: str, *, unknown_order_id: str, callback_url: str) -> Invoice:
        """Created, read, found by its order id, and given back by a repeated create; the invoice as created."""
        invoice = self.create_order_invoice(order_id, callback_url=callback_url)
        self.checks.require(
            invoice.status == "awaiting_payment"
            and self.is_decimal(invoice.amount_due)
            and invoice.metadata == {"customer_id": 77}
            and invoice.callback_url == callback_url,
            message=f"created invoice {invoice.status} {invoice.amount_due!r} {invoice.metadata}",
        )
        self.checks.require(
            self.client.invoices.get(invoice.id) == invoice, message="invoices.get differs from the created invoice"
        )
        found_invoice = self.client.invoices.find_by_order_id(order_id)
        self.checks.require(
            found_invoice is not None and found_invoice.id == invoice.id, message="order lookup missed the invoice"
        )
        self.checks.require(
            self.client.invoices.find_by_order_id(unknown_order_id) is None,
            message="unknown order id found something",
        )
        repeated_invoice = self.create_order_invoice(order_id, callback_url=callback_url)
        self.checks.require(repeated_invoice.id == invoice.id, message="a repeated order_id made a second invoice")
        return invoice

    def is_decimal(self, amount: object) -> bool:
        """The SDK promises exact amounts: a text or a float here is a failure."""
        match amount:
            case Decimal():
                return True
        return False

    def check_csv_export(self, invoice_id: str, *, async_csv_bytes: bytes) -> bytes:
        """The same bytes as the async client's, the invoice's rows present."""
        csv_bytes = b"".join(self.client.invoices.export_csv())
        self.checks.require(len(csv_bytes) > 0, message="invoices.export_csv gave nothing")
        self.checks.require(csv_bytes == async_csv_bytes, message="the async CSV differs from the sync CSV")
        csv_lines = csv_bytes.decode().splitlines()
        self.checks.require(
            csv_lines[0].startswith("row_kind,occurred_at,invoice_id"), message=f"CSV header {csv_lines[0][:80]}"
        )
        invoice_row_kinds = sorted(line.split(",")[0] for line in csv_lines[1:] if f",{invoice_id}," in line)
        self.checks.require(
            invoice_row_kinds == ["invoice", "payment", "sweep"],
            message=f"CSV rows of the invoice {invoice_row_kinds}",
        )
        return csv_bytes

    def check_payment_link(self) -> str:
        """Created, listed, read and closed; its id."""
        payment_link = self.client.payment_links.create(
            price={"amount": "2", "currency": "USD"}, quantity=2, accepted_assets=self.usdc_on_fork, note="SDK e2e link"
        )
        self.checks.require(
            payment_link.status == "open" and payment_link.slots_left == 2, message=f"link {payment_link.status}"
        )
        self.checks.require(
            payment_link.id in {link.id for link in self.client.payment_links.iterate()},
            message="payment_links missed it",
        )
        self.checks.require(self.client.payment_links.get(payment_link.id).quantity == 2, message="payment_links.get")
        self.checks.require(
            self.client.payment_links.list_invoices(payment_link.id).items == [], message="a new link has invoices"
        )
        closed_link = self.client.payment_links.close(payment_link.id)
        self.checks.require(
            closed_link.status == "closed" and closed_link.closed_at is not None,
            message=f"closed {closed_link.status}",
        )
        return payment_link.id

    def check_deposit_address(self, *, reference_prefix: str) -> str:
        """Created twice as one address, read and listed by its reference's prefix; its id."""
        customer_reference = f"{reference_prefix}customer-77"
        deposit_address = self.client.deposit_addresses.create(
            customer_reference=customer_reference, chain_id=self.chain_key, asset_symbols=["USDC"]
        )
        repeated_address = self.client.deposit_addresses.create(
            customer_reference=customer_reference, chain_id=self.chain_key, asset_symbols=["USDC"]
        )
        self.checks.require(
            repeated_address.id == deposit_address.id, message="a repeated customer_reference made a second address"
        )
        read_address = self.client.deposit_addresses.get(deposit_address.id)
        self.checks.require(
            read_address.address == deposit_address.address and read_address.payments == [],
            message="deposit_addresses.get",
        )
        listed_ids = [
            address.id for address in self.client.deposit_addresses.iterate(customer_reference_prefix=reference_prefix)
        ]
        self.checks.require(listed_ids == [deposit_address.id], message=f"deposit addresses by prefix {listed_ids}")
        return deposit_address.id

    def check_schedule(self) -> str:
        """A schedule that starts tomorrow: created, paused, resumed and cancelled; its id."""
        schedule = self.client.schedules.create(
            price={"amount": "2", "currency": "USD"},
            interval="monthly",
            starts_at=datetime.now(UTC) + timedelta(days=1),
            accepted_assets=self.usdc_on_fork,
        )
        self.checks.require(
            self.client.schedules.list_invoices(schedule.id).items == [], message="a schedule billed before its start"
        )
        schedule_statuses = [
            schedule.status,
            self.client.schedules.pause(schedule.id).status,
            self.client.schedules.resume(schedule.id).status,
            self.client.schedules.cancel(schedule.id).status,
        ]
        self.checks.require(
            schedule_statuses == ["active", "paused", "active", "cancelled"], message=f"schedule {schedule_statuses}"
        )
        return schedule.id

    def check_first_event_page(self, invoice_id: str) -> int:
        """The invoice's ``invoice.paid`` is there, parsed as an ``Invoice``; how many events the page holds."""
        event_page = self.client.events.list(limit=50)
        paid_events = [
            event for event in event_page.items if (event.invoice_id, event.type) == (invoice_id, "invoice.paid")
        ]
        self.checks.require(bool(paid_events), message="events.list: no invoice.paid")
        paid_event_invoice = paid_events[0].invoice
        self.checks.require(
            paid_event_invoice is not None and InvoiceChecker().is_paid(paid_event_invoice),
            message="events.list: no parsed invoice.paid",
        )
        return len(event_page.items)

    def check_unknown_invoice(self, unknown_invoice_id: str) -> None:
        try:
            self.client.invoices.get(unknown_invoice_id)
        except httpx.HTTPStatusError as error:
            self.checks.require(
                error.response.status_code == 404 and error.response.json()["detail"] == "invoice_not_found",
                message=f"404 as {error.response.text}",
            )
        else:
            raise AssertionError(f"reading {unknown_invoice_id} did not raise HTTPStatusError")


class AsyncSDKClientChecks:
    """Reads one account through the async client."""

    def __init__(self, async_client: AsyncPayClient) -> None:
        self.async_client = async_client
        self.checks = FlowChecks()

    async def wait_until_paid_and_swept(self, invoice_id: str) -> Invoice:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while True:
            invoice = await self.async_client.invoices.get(invoice_id)
            if InvoiceChecker().is_paid(invoice) and invoice.sweeps and invoice.sweeps[-1].status == "final":
                return invoice
            self.checks.require(
                time.monotonic() < deadline, message=f"{invoice_id}: not paid and swept in {SCENARIO_TIMEOUT_SECONDS} s"
            )
            await asyncio.sleep(1)

    async def check_order_lookups(self, invoice_id: str, *, order_id: str, order_id_prefix: str) -> None:
        found_invoice = await self.async_client.invoices.find_by_order_id(order_id)
        self.checks.require(
            found_invoice is not None and found_invoice.id == invoice_id,
            message="async order lookup missed the invoice",
        )
        prefixed_ids = [
            invoice.id async for invoice in self.async_client.invoices.iterate(order_id_prefix=order_id_prefix)
        ]
        self.checks.require(prefixed_ids == [invoice_id], message=f"async prefix iteration gave {prefixed_ids}")

    async def export_csv(self) -> bytes:
        return b"".join([chunk async for chunk in self.async_client.invoices.export_csv()])

    async def check_paid_event(self, invoice_id: str) -> None:
        events = [(event.invoice_id, event.type) async for event in self.async_client.events.iterate(page_size=10)]
        self.checks.require((invoice_id, "invoice.paid") in events, message=f"async events {events}")

    async def check_unknown_invoice(self, unknown_invoice_id: str) -> None:
        try:
            await self.async_client.invoices.get(unknown_invoice_id)
        except httpx.HTTPStatusError as error:
            self.checks.require(
                error.response.status_code == 404 and error.response.json()["detail"] == "invoice_not_found",
                message=f"async 404 as {error.response.text}",
            )
        else:
            raise AssertionError("async read of an unknown invoice did not raise HTTPStatusError")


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
            paid_invoice = event and event.invoice
            self.checks.require(
                event is not None
                and not event.is_test
                and not event.id.startswith("test_")
                and paid_invoice is not None
                and paid_invoice.id == invoice_id
                and InvoiceChecker().is_paid(paid_invoice),
                message=f"real delivery parsed as {event}",
            )
        self.check_forgeries_are_rejected(paid_records[0])
        return {"paid_deliveries_verified": sorted(str(record["path"]) for record in paid_records)}

    async def check_test_delivery(self) -> str:
        """ "Send test event" for ``invoice.paid`` (a session route, not the SDK's): the SDK verifies it, marks it a
        test, and answers None unless tests are accepted. Returns the sample invoice's id."""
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
        if event is None or not event.is_test or not event.id.startswith("test_") or event.invoice is None:
            raise AssertionError(f"test delivery parsed as {event}")
        self.checks.require(
            self.is_rejected(test_record, accept_tests=False), message="a test delivery passed with accept_tests=False"
        )
        return str(event.invoice.id)

    def select_test_records(self, records: list[dict[str, object]]) -> list[dict[str, object]]:
        return [record for record in records if self.webhook_receiver.read_body(record).get("is_test") is True]

    def check_forgeries_are_rejected(self, record: dict[str, object]) -> None:
        """A changed body and another secret both answer None."""
        tampered_record = {**record, "body": f"{record['body']} "}
        other_secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
        self.checks.require(
            self.is_rejected(tampered_record, accept_tests=True)
            and self.is_rejected(record, accept_tests=True, webhook_secret=other_secret),
            message="WebhookVerifier accepted a tampered body or a wrong secret",
        )

    def is_rejected(self, record: dict[str, object], *, accept_tests: bool, webhook_secret: str | None = None) -> bool:
        return self.verify_record(record, accept_tests=accept_tests, webhook_secret=webhook_secret) is None

    def verify_record(
        self, record: dict[str, object], *, accept_tests: bool, webhook_secret: str | None = None
    ) -> WebhookEvent | None:
        """The SDK's check under the account's secret unless another is given."""
        return WebhookVerifier(self.merchant.webhook_secret if webhook_secret is None else webhook_secret).verify(
            str(record["body"]).encode(), headers=self.read_record_headers(record), accept_tests=accept_tests
        )

    def read_record_headers(self, record: dict[str, object]) -> dict[str, str]:
        match record["headers"]:
            case dict() as record_headers:
                return {str(name): str(value) for name, value in record_headers.items()}
        raise AssertionError("a receiver record without headers")


class PythonSDKScenarios:
    """The one scenario of this flow."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.payer = stack.accounts.create()
        self.api_origin = stack.addresses.api_url.removesuffix("/api/v1")

    def scenarios(self) -> Scenarios:
        return {"scenario_python_sdk": self.scenario_python_sdk}

    async def scenario_python_sdk(self) -> dict[str, object]:
        """The module docstring's steps, with both clients, on a fresh account."""
        payout_address = Account.create().address
        webhook_receiver = self.stack.webhook_receiver
        await webhook_receiver.start(receiver_environment={})
        try:
            merchant = await self.stack.sign_up_merchant(payout_address)
            webhook_checks = SDKWebhookChecks(self.stack, merchant=merchant)
            order_id_prefix = f"sdk-{secrets.token_hex(4)}:"
            order_id = f"{order_id_prefix}order-1"
            callback_path = f"/hooks/callback?order={order_id}"
            with PayClient(merchant.api_token, base_url=self.api_origin, timeout=SDK_TIMEOUT_SECONDS) as client:
                client_checks = SyncSDKClientChecks(client, chain_key=self.stack.chain.network.chain_key)
                client_checks.check_chains_and_rates()
                invoice = client_checks.check_order_invoice(
                    order_id,
                    unknown_order_id=f"{order_id_prefix}none",
                    callback_url=f"http://{webhook_receiver.container_name}:8080{callback_path}",
                )
                await self.pay_invoice_on_fork(invoice)
                paid_invoice, async_csv_bytes = await self.run_async_client_steps(
                    merchant.api_token, invoice_id=invoice.id, order_id=order_id, order_id_prefix=order_id_prefix
                )
                self.checks.require(
                    paid_invoice.amount_received == invoice.amount_due,
                    message=f"received {paid_invoice.amount_received}",
                )
                delivery_summary = await webhook_checks.check_paid_deliveries(invoice.id, callback_path=callback_path)
                csv_bytes = client_checks.check_csv_export(invoice.id, async_csv_bytes=async_csv_bytes)
                payment_link_id = client_checks.check_payment_link()
                deposit_address_id = client_checks.check_deposit_address(reference_prefix=order_id_prefix)
                schedule_id = client_checks.check_schedule()
                event_count = client_checks.check_first_event_page(invoice.id)
                sample_invoice_id = await webhook_checks.check_test_delivery()
                for unknown_invoice_id in (UNKNOWN_INVOICE_ID, sample_invoice_id):
                    client_checks.check_unknown_invoice(unknown_invoice_id)
            return {
                "invoice_id": invoice.id,
                "csv_bytes": len(csv_bytes),
                "payment_link_id": payment_link_id,
                "deposit_address_id": deposit_address_id,
                "schedule_id": schedule_id,
                "event_count_first_page": event_count,
                "test_delivery_invoice_id": sample_invoice_id,
                "bad_token_code": self.check_unknown_token(invoice.id),
                **delivery_summary,
            }
        finally:
            await webhook_receiver.stop()

    async def pay_invoice_on_fork(self, invoice: Invoice) -> None:
        chain = self.stack.chain
        self.checks.require(
            invoice.deposit_address is not None and invoice.amount_due is not None,
            message="invoice has no deposit or amount",
        )
        await chain.fund_with_usdc(self.payer.address, base_units=10 * chain.network.usdc_base_units)
        base_units = chain.to_base_units(str(invoice.amount_due), decimals=6)
        await chain.pay_usdc(str(invoice.deposit_address), sender=self.payer.address, base_units=base_units)

    async def run_async_client_steps(
        self, api_token: str, *, invoice_id: str, order_id: str, order_id_prefix: str
    ) -> tuple[Invoice, bytes]:
        """Waits for the payment, then the async reads: order lookup, prefix iteration, CSV chunks, events, a 404."""
        async with AsyncPayClient(api_token, base_url=self.api_origin, timeout=SDK_TIMEOUT_SECONDS) as async_client:
            client_checks = AsyncSDKClientChecks(async_client)
            paid_invoice = await client_checks.wait_until_paid_and_swept(invoice_id)
            await client_checks.check_order_lookups(invoice_id, order_id=order_id, order_id_prefix=order_id_prefix)
            csv_bytes = await client_checks.export_csv()
            await client_checks.check_paid_event(invoice_id)
            await client_checks.check_unknown_invoice(UNKNOWN_INVOICE_ID)
        return paid_invoice, csv_bytes

    def check_unknown_token(self, invoice_id: str) -> str:
        """A well-formed token no account has reads nothing; the error's code."""
        with PayClient("pay_tok_" + secrets.token_urlsafe(32), base_url=self.api_origin) as unknown_token_client:
            try:
                unknown_token_client.invoices.get(invoice_id)
            except httpx.HTTPStatusError as error:
                error_code = error.response.json()["detail"]
                self.checks.require(
                    error.response.status_code == 401 and error_code == "api_token_invalid",
                    message=f"bad token as {error_code}",
                )
                return error_code
        raise AssertionError("an unknown token read an invoice")


if __name__ == "__main__":
    command = FlowCommand(
        flow_name="python_sdk_flow",
        description="Fork e2e of the Python SDK (sdk/python/), run by hand when the SDK or the API routes it calls change:",
        takes_scenario_names=False,
    )
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    sys.exit(uvloop.run(stack.run_scenarios(PythonSDKScenarios(stack).scenarios())))
