"""Fork e2e of the Python SDK (sdk/python/), run by hand when the SDK or the API routes it calls change:

    uv run --project backend --with-editable sdk/python python e2e/python_sdk_flow.py [--scratch-folder DIR] [--keep-stack]

On its own fork stack (e2e/fork_stack.py; ``PAY_E2E_STACK_NAME`` and the port variables keep it apart from others) a
fresh account makes an API token and a webhook on /settings (``ForkStack.sign_up_merchant``), then the SDK
alone, ``PayClient`` and ``AsyncPayClient`` both:

- reads ``/chains`` and ``/rates`` typed (USDC at exactly 1);
- creates a 5 USD USDC invoice with ``order_id``, ``metadata``, ``return_url``, ``success_url`` and ``callback_url``,
  reads it, finds it by ``order_id`` (sync and async), and gets the same invoice back from a repeated create;
- pays it on the fork and waits (async) until it is paid and swept; ``WebhookVerifier`` accepts the real
  ``invoice.paid`` delivery at the webhook and at the callback, and refuses a tampered body and a wrong secret;
- exports the CSV with both clients (the same bytes, the invoice's rows present);
- creates, lists, reads and closes a payment link; creates a deposit address twice (one address), reads it and lists it
  by prefix; creates, pauses, resumes and cancels a schedule that starts tomorrow;
- lists the token's events (sync page, async iteration) with the invoice's ``invoice.paid`` parsed as an ``Invoice``;
- verifies a "Send test event" delivery (``is_test``, and refused unless tests are accepted), and gets
  ``PayNotFoundError`` for an unknown invoice (both clients) and ``PayAuthenticationError`` for a bad token.

The log and results go to the scratch folder; the stack is removed at the end unless ``--keep-stack``.
"""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
import json
import secrets
import sys
import time

from eth_account import Account
from flow_checks import FlowChecks
from flow_command import FlowCommand, Scenarios
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from pay_7331 import (
    AsyncPayClient,
    Invoice,
    PayAuthenticationError,
    PayClient,
    PayNotFoundError,
    WebhookEvent,
    WebhookVerificationError,
    WebhookVerifier,
)
from stack_addresses import StackAddresses
import uvloop

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
API_URL = ADDRESSES.api_url
FORK_CHAIN_KEY = NETWORK.chain_key
USDC_ADDRESS = NETWORK.usdc_address
USDC_BASE_UNITS = NETWORK.usdc_base_units

SDK_FLOW_PAYER = Account.create()
API_ORIGIN = API_URL.removesuffix("/api/v1")
# A well-formed invoice id no account has (``inv_`` and 22 base58 characters).
UNKNOWN_INVOICE_ID = "inv_" + "1" * 22
SDK_TIMEOUT_SECONDS = 60


def read_record_headers(record: dict[str, object]) -> dict[str, str]:
    record_headers = record["headers"]
    if not isinstance(record_headers, dict):
        raise AssertionError("a receiver record without headers")
    return {str(name): str(value) for name, value in record_headers.items()}


def verify_receiver_record(record: dict[str, object], *, webhook_secret: str, accept_tests: bool) -> WebhookEvent:
    """The SDK's check of one delivery as the receiver got it: the body's exact bytes and its three headers."""
    return WebhookVerifier(webhook_secret).verify(
        str(record["body"]).encode(), headers=read_record_headers(record), accept_tests=accept_tests
    )


def check_webhook_refusals(record: dict[str, object], *, webhook_secret: str) -> None:
    """A changed body and another secret are both refused."""
    headers = read_record_headers(record)
    tampered_body = str(record["body"]).encode() + b" "
    other_secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    for body, secret in [(tampered_body, webhook_secret), (str(record["body"]).encode(), other_secret)]:
        try:
            WebhookVerifier(secret).verify(body, headers=headers, accept_tests=True)
        except WebhookVerificationError:
            continue
        CHECKS.require(False, message="WebhookVerifier accepted a tampered body or a wrong secret")


async def check_paid_deliveries(
    context: ForkStack, *, webhook_secret: str, invoice_id: str, callback_path: str
) -> dict[str, object]:
    """``invoice.paid`` at the account webhook and at the invoice's callback, each verified by the SDK at once (the
    5-minute window), parsed as the invoice, not a test."""

    def this_invoice_paid(records: list[dict[str, object]]) -> list[dict[str, object]]:
        return [
            record
            for record in context.webhook_receiver.select_records(records, event_type="invoice.paid")
            if json.loads(str(record["body"]))["data"]["invoice"]["id"] == invoice_id
        ]

    records = await context.webhook_receiver.wait_for_records(
        description="invoice.paid at the webhook and the callback",
        condition=lambda records: (
            {str(record["path"]) for record in this_invoice_paid(records)}
            >= {context.webhook_receiver.path, callback_path}
        ),
    )
    paid_records = this_invoice_paid(records)
    for record in paid_records:
        event = verify_receiver_record(record, webhook_secret=webhook_secret, accept_tests=False)
        paid_invoice = event.invoice
        CHECKS.require(
            not event.is_test
            and not event.id.startswith("test_")
            and paid_invoice is not None
            and paid_invoice.id == invoice_id
            and paid_invoice.is_paid,
            message=f"real delivery parsed as {event.type} is_test={event.is_test} invoice={paid_invoice and paid_invoice.id}",
        )
    check_webhook_refusals(paid_records[0], webhook_secret=webhook_secret)
    return {"paid_deliveries_verified": sorted(str(record["path"]) for record in paid_records)}


async def check_test_delivery(context: ForkStack, *, webhook_secret: str, session_headers: dict[str, str]) -> str:
    """ "Send test event" for ``invoice.paid`` (a session route, not the SDK's): the SDK verifies it, marks it a test,
    and refuses it unless tests are accepted."""
    reply = await context.http_client.post(
        f"{API_URL}/account/webhook/test-events", json={"event_type": "invoice.paid"}, headers=session_headers
    )
    CHECKS.require(reply.status_code == 202, message=f"test event: {reply.status_code} {reply.text[:200]}")

    def test_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
        return [record for record in records if json.loads(str(record["body"])).get("is_test") is True]

    records = await context.webhook_receiver.wait_for_records(
        description="the test delivery", condition=lambda r: bool(test_records(r))
    )
    test_record = test_records(records)[0]
    event = verify_receiver_record(test_record, webhook_secret=webhook_secret, accept_tests=True)
    sample_invoice = event.invoice
    CHECKS.require(
        event.is_test and event.id.startswith("test_") and sample_invoice is not None,
        message=f"test delivery parsed as is_test={event.is_test} id={event.id}",
    )
    try:
        verify_receiver_record(test_record, webhook_secret=webhook_secret, accept_tests=False)
    except WebhookVerificationError:
        pass
    else:
        CHECKS.require(False, message="a test delivery passed with accept_tests=False")
    return str(sample_invoice.id if sample_invoice else "")


async def pay_invoice_on_fork(context: ForkStack, *, invoice: Invoice) -> None:
    CHECKS.require(
        invoice.deposit_address is not None and invoice.amount_due is not None,
        message="invoice has no deposit or amount",
    )
    await context.chain.fund_with_usdc(SDK_FLOW_PAYER.address, base_units=10 * USDC_BASE_UNITS)
    base_units = context.chain.to_base_units(str(invoice.amount_due), decimals=6)
    transfer_data = context.chain.build_erc20_transfer_data(str(invoice.deposit_address), base_units=base_units)
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=SDK_FLOW_PAYER.address, to=USDC_ADDRESS, data=transfer_data),
    )


async def wait_until_paid_and_swept(async_client: AsyncPayClient, *, invoice_id: str) -> Invoice:
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while True:
        invoice = await async_client.invoices.get(invoice_id)
        if invoice.is_paid and invoice.sweeps and invoice.sweeps[-1].status == "final":
            return invoice
        CHECKS.require(
            time.monotonic() < deadline, message=f"{invoice_id}: not paid and swept in {SCENARIO_TIMEOUT_SECONDS} s"
        )
        await asyncio.sleep(1)


async def run_async_client_steps(
    *, api_token: str, invoice_id: str, order_id: str, order_id_prefix: str
) -> tuple[Invoice, bytes]:
    """Waits for the payment, then the async reads: order lookup, prefix iteration, CSV chunks, events, a 404."""
    async with AsyncPayClient(api_token, base_url=API_ORIGIN, timeout=SDK_TIMEOUT_SECONDS) as async_client:
        paid_invoice = await wait_until_paid_and_swept(async_client, invoice_id=invoice_id)
        found_invoice = await async_client.invoices.find_by_order_id(order_id)
        CHECKS.require(
            found_invoice is not None and found_invoice.id == invoice_id,
            message="async order lookup missed the invoice",
        )
        prefixed_ids = [invoice.id async for invoice in async_client.invoices.iterate(order_id_prefix=order_id_prefix)]
        CHECKS.require(prefixed_ids == [invoice_id], message=f"async prefix iteration gave {prefixed_ids}")
        csv_chunks = [chunk async for chunk in async_client.invoices.export_csv()]
        event_types_by_invoice: dict[str | None, set[str]] = {}
        async for event in async_client.events.iterate(page_size=10):
            event_types_by_invoice.setdefault(event.invoice_id, set()).add(event.type)
        CHECKS.require(
            "invoice.paid" in event_types_by_invoice.get(invoice_id, set()),
            message=f"async events {event_types_by_invoice}",
        )
        try:
            await async_client.invoices.get(UNKNOWN_INVOICE_ID)
        except PayNotFoundError as error:
            CHECKS.require(error.status_code == 404 and bool(error.code), message=f"async 404 as {error.code}")
        else:
            CHECKS.require(False, message="async read of an unknown invoice did not raise PayNotFoundError")
    return paid_invoice, b"".join(csv_chunks)


async def scenario_python_sdk(context: ForkStack) -> dict[str, object]:
    payout_address = Account.create().address
    await context.webhook_receiver.start(receiver_environment={})
    try:
        merchant = await context.sign_up_merchant(payout_address)
        api_token, webhook_secret = merchant.api_token, merchant.webhook_secret
        session_headers = merchant.session_headers
        order_id_prefix = f"sdk-{secrets.token_hex(4)}:"
        order_id = f"{order_id_prefix}order-1"
        callback_path = f"/hooks/callback?order={order_id}"
        with PayClient(api_token, base_url=API_ORIGIN, timeout=SDK_TIMEOUT_SECONDS) as client:
            chains = client.chains.list().items
            CHECKS.require(
                any(chain.id == FORK_CHAIN_KEY and chain.assets for chain in chains),
                message="chains.list: no fork chain",
            )
            usdc_rates = [
                rate
                for rate in client.rates.list().items
                if (rate.chain_id, rate.asset_symbol) == (FORK_CHAIN_KEY, "USDC")
            ]
            CHECKS.require([rate.usd for rate in usdc_rates] == [Decimal(1)], message=f"USDC rate {usdc_rates}")
            callback_url = f"http://{context.webhook_receiver.container_name}:8080{callback_path}"

            usdc_on_fork = {FORK_CHAIN_KEY: ["USDC"]}

            def create_order_invoice() -> Invoice:
                return client.invoices.create(
                    price={"amount": "5", "currency": "USD"}, accepted_assets=usdc_on_fork, order_id=order_id,
                    note="SDK e2e", metadata={"customer_id": 77}, return_url="https://shop.example/cart",
                    success_url="https://shop.example/thanks", callback_url=callback_url,
                )  # fmt: skip

            invoice = create_order_invoice()
            CHECKS.require(
                invoice.status == "awaiting_payment"
                and invoice.amount_due is not None
                and isinstance(invoice.amount_due, Decimal)
                and invoice.metadata == {"customer_id": 77}
                and invoice.callback_url == callback_url,
                message=f"created invoice {invoice.status} {invoice.amount_due!r} {invoice.metadata}",
            )
            CHECKS.require(
                client.invoices.get(invoice.id) == invoice, message="invoices.get differs from the created invoice"
            )
            found_invoice = client.invoices.find_by_order_id(order_id)
            CHECKS.require(
                found_invoice is not None and found_invoice.id == invoice.id, message="order lookup missed the invoice"
            )
            CHECKS.require(
                client.invoices.find_by_order_id(f"{order_id_prefix}none") is None,
                message="unknown order id found something",
            )
            repeated_invoice = create_order_invoice()
            CHECKS.require(repeated_invoice.id == invoice.id, message="a repeated order_id made a second invoice")

            await pay_invoice_on_fork(context, invoice=invoice)
            paid_invoice, async_csv_bytes = await run_async_client_steps(
                api_token=api_token, invoice_id=invoice.id, order_id=order_id, order_id_prefix=order_id_prefix
            )
            CHECKS.require(
                paid_invoice.amount_received == invoice.amount_due, message=f"received {paid_invoice.amount_received}"
            )
            delivery_summary = await check_paid_deliveries(
                context, webhook_secret=webhook_secret, invoice_id=invoice.id, callback_path=callback_path
            )

            csv_bytes = b"".join(client.invoices.export_csv())
            CHECKS.require(len(csv_bytes) > 0, message="invoices.export_csv gave nothing")
            CHECKS.require(csv_bytes == async_csv_bytes, message="the async CSV differs from the sync CSV")
            csv_lines = csv_bytes.decode().splitlines()
            CHECKS.require(
                csv_lines[0].startswith("row_kind,occurred_at,invoice_id"), message=f"CSV header {csv_lines[0][:80]}"
            )
            invoice_row_kinds = sorted(line.split(",")[0] for line in csv_lines[1:] if f",{invoice.id}," in line)
            CHECKS.require(
                invoice_row_kinds == ["invoice", "payment", "sweep"],
                message=f"CSV rows of the invoice {invoice_row_kinds}",
            )

            payment_link = client.payment_links.create(
                price={"amount": "2", "currency": "USD"}, quantity=2, accepted_assets=usdc_on_fork, note="SDK e2e link"
            )
            CHECKS.require(
                payment_link.status == "open" and payment_link.slots_left == 2, message=f"link {payment_link.status}"
            )
            CHECKS.require(
                payment_link.id in {link.id for link in client.payment_links.iterate()},
                message="payment_links missed it",
            )
            CHECKS.require(client.payment_links.get(payment_link.id).quantity == 2, message="payment_links.get")
            CHECKS.require(
                client.payment_links.list_invoices(payment_link.id).items == [], message="a new link has invoices"
            )
            closed_link = client.payment_links.close(payment_link.id)
            CHECKS.require(
                closed_link.status == "closed" and closed_link.closed_at is not None,
                message=f"closed {closed_link.status}",
            )

            customer_reference = f"{order_id_prefix}customer-77"
            deposit_address = client.deposit_addresses.create(
                customer_reference=customer_reference, chain_id=FORK_CHAIN_KEY, asset_symbols=["USDC"]
            )
            repeated_address = client.deposit_addresses.create(
                customer_reference=customer_reference, chain_id=FORK_CHAIN_KEY, asset_symbols=["USDC"]
            )
            CHECKS.require(
                repeated_address.id == deposit_address.id, message="a repeated customer_reference made a second address"
            )
            read_address = client.deposit_addresses.get(deposit_address.id)
            CHECKS.require(
                read_address.address == deposit_address.address and read_address.payments == [],
                message="deposit_addresses.get",
            )
            listed_ids = [
                address.id for address in client.deposit_addresses.iterate(customer_reference_prefix=order_id_prefix)
            ]
            CHECKS.require(listed_ids == [deposit_address.id], message=f"deposit addresses by prefix {listed_ids}")

            schedule = client.schedules.create(
                price={"amount": "2", "currency": "USD"},
                interval="monthly",
                starts_at=datetime.now(UTC) + timedelta(days=1),
                accepted_assets=usdc_on_fork,
            )
            CHECKS.require(
                client.schedules.list_invoices(schedule.id).items == [], message="a schedule billed before its start"
            )
            schedule_statuses = [
                schedule.status,
                client.schedules.pause(schedule.id).status,
                client.schedules.resume(schedule.id).status,
                client.schedules.cancel(schedule.id).status,
            ]
            CHECKS.require(
                schedule_statuses == ["active", "paused", "active", "cancelled"],
                message=f"schedule {schedule_statuses}",
            )

            event_page = client.events.list(limit=50)
            paid_events = [
                event for event in event_page.items if (event.invoice_id, event.type) == (invoice.id, "invoice.paid")
            ]
            paid_event_invoice = paid_events[0].invoice if paid_events else None
            CHECKS.require(
                paid_event_invoice is not None and paid_event_invoice.is_paid,
                message="events.list: no parsed invoice.paid",
            )

            sample_invoice_id = await check_test_delivery(
                context, webhook_secret=webhook_secret, session_headers=session_headers
            )
            for unknown_invoice_id in (UNKNOWN_INVOICE_ID, sample_invoice_id):
                try:
                    client.invoices.get(unknown_invoice_id)
                except PayNotFoundError as error:
                    CHECKS.require(
                        error.status_code == 404 and bool(error.code) and bool(error.message), message=f"404 as {error}"
                    )
                else:
                    CHECKS.require(False, message=f"reading {unknown_invoice_id} did not raise PayNotFoundError")
        with PayClient("pay_tok_" + secrets.token_urlsafe(32), base_url=API_ORIGIN) as unknown_token_client:
            try:
                unknown_token_client.invoices.get(invoice.id)
            except PayAuthenticationError as error:
                CHECKS.require(
                    error.status_code == 401 and error.code == "api_token_invalid", message=f"bad token as {error.code}"
                )
                bad_token_code = error.code
            else:
                CHECKS.require(False, message="an unknown token read an invoice")
                bad_token_code = ""
        return {
            "invoice_id": invoice.id,
            "csv_bytes": len(csv_bytes),
            "payment_link_id": payment_link.id,
            "deposit_address_id": deposit_address.id,
            "schedule_id": schedule.id,
            "event_count_first_page": len(event_page.items),
            "test_delivery_invoice_id": sample_invoice_id,
            "bad_token_code": bad_token_code,
            **delivery_summary,
        }
    finally:
        await context.webhook_receiver.stop()


class PythonSdkScenarios:
    """The one scenario of this flow."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(SDK_FLOW_PAYER)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_python_sdk": partial(scenario_python_sdk, self.stack),
        }


async def main() -> int:
    command = FlowCommand(
        flow_name="python_sdk_flow", description=(__doc__ or "").splitlines()[0], takes_scenario_names=False
    )
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    return await stack.run_scenarios(PythonSdkScenarios(stack).scenarios())


if __name__ == "__main__":
    sys.exit(uvloop.run(main()))
