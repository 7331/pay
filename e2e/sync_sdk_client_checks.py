"""The Python SDK's ``PayClient`` on a real account, for python_sdk_flow.py."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from flow_checks import FlowChecks
import httpx
from pay_7331.client import PayClient
from pay_7331.invoices.invoice_checker import InvoiceChecker
from pay_7331.models import Invoice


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
        paid_event_invoice = paid_events[0].invoice if paid_events else None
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
