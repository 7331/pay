"""Fork e2e scenario for an account's own server (2026-10-21; PLAN.md sections 7, 8.3 and 12), run by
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
  (``deposit_address.*``, PLAN.md section 17): each arrives signed under the account's secret (Standard Webhooks),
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

import asyncio
import csv
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
import io
import json
import re
import secrets
import time

from docs_responses import DocsResponses
from eth_account import Account
from flow_checks import FlowChecks
from flow_command import Scenarios
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from stack_addresses import StackAddresses
from standardwebhooks import Webhook
from static_deposit_addresses import StaticDepositAddresses

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
API_URL = ADDRESSES.api_url
FORK_CHAIN_KEY = NETWORK.chain_key
USDC_ADDRESS = NETWORK.usdc_address
USDC_BASE_UNITS = NETWORK.usdc_base_units
CHAINS_TOML = CHAINS.tables

MERCHANT_OPERATIONS_PAYER = Account.create()
INVOICE_EXPORT_COLUMNS = [
    "row_kind", "occurred_at", "invoice_id", "invoice_created_at", "order_id", "invoice_status",
    "is_partial_payment_accepted", "has_late_payment", "note", "price_currency", "price_amount", "chain_id",
    "asset_symbol", "amount_due", "amount_received", "destination_address", "deposit_address", "paid_at",
    "payment_link_id", "row_status", "row_asset_symbol", "row_amount", "asset_price_usd", "transaction_hash", "block_number",
    "from_address", "to_address",
]  # fmt: skip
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
# A spreadsheet would run it (a full-width = up front, a plain one after a ';' separator): the export writes a ' before
# each (OWASP CSV injection).
FORMULA_NOTE = "\uff1d1+1 e2e;=2+2"
NEUTRALIZED_FORMULA_NOTE = "'\uff1d1+1 e2e;'=2+2"


async def check_rates(context: ForkStack) -> dict[str, object]:
    reply = await context.http_client.get(f"{API_URL}/rates")
    CHECKS.require(reply.status_code == 200, message=f"GET /rates: {reply.status_code} {reply.text[:200]}")
    CHECKS.require(reply.headers.get("cache-control") == "public, max-age=10",
          message=f"GET /rates cache-control: {reply.headers.get('cache-control')}")  # fmt: skip
    rates = reply.json()["items"]
    fork_rates = {rate["asset_symbol"]: rate for rate in rates if rate["chain_id"] == FORK_CHAIN_KEY}
    fork_asset_symbols = [asset["symbol"] for asset in CHAINS_TOML[FORK_CHAIN_KEY]["assets"]]
    CHECKS.require(sorted(fork_rates) == sorted(fork_asset_symbols), message=f"GET /rates listed {sorted(fork_rates)}")
    CHECKS.require(
        fork_rates["USDC"]["usd"] == "1",
        message=f"USDC at {fork_rates['USDC']['usd']} USD, expected exactly 1 (the peg)",
    )
    for symbol, rate in fork_rates.items():
        CHECKS.require(rate["usd"] is not None and Decimal(rate["usd"]) > 0 and Decimal(rate["eur"]) > 0,
              message=f"{symbol}: usd {rate['usd']} eur {rate['eur']}")  # fmt: skip
    return reply.json()


async def wait_for_token_invoice(
    context: ForkStack, *, invoice_id: str, bearer_headers: dict[str, str]
) -> dict[str, object]:
    """Paid, and its sweep final, read with the account's own token."""
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while True:
        invoice = (await context.http_client.get(f"{API_URL}/invoices/{invoice_id}", headers=bearer_headers)).json()
        sweeps = invoice.get("sweeps") or []
        if invoice.get("status") == "paid" and sweeps and sweeps[-1]["status"] == "final":
            return invoice
        CHECKS.require(
            time.monotonic() < deadline, message=f"{invoice_id}: not paid and swept in {SCENARIO_TIMEOUT_SECONDS} s"
        )
        await asyncio.sleep(1)


def read_csv_rows(csv_text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(csv_text, newline=""))
    return list(reader.fieldnames or []), list(reader)


async def check_invoice_export(
    context: ForkStack,
    *,
    bearer_headers: dict[str, str],
    session_headers: dict[str, str],
    invoice: dict[str, object],
    payer_address: str,
) -> str:
    """The CSV by token and by session, its header and the paid invoice's rows; returns the token's CSV."""
    token_reply = await context.http_client.get(f"{API_URL}/invoices/export.csv", headers=bearer_headers)
    CHECKS.require(
        token_reply.status_code == 200, message=f"export by token: {token_reply.status_code} {token_reply.text[:200]}"
    )
    CHECKS.require(token_reply.headers.get("content-type", "").startswith("text/csv"),
          message=f"export content-type {token_reply.headers.get('content-type')}")  # fmt: skip
    CHECKS.require(
        "attachment" in token_reply.headers.get("content-disposition", ""), message="export is not an attachment"
    )
    session_reply = await context.http_client.get(f"{API_URL}/invoices/export.csv", headers=session_headers)
    CHECKS.require(session_reply.status_code == 200, message=f"export by session: {session_reply.status_code}")
    CHECKS.require(session_reply.text == token_reply.text, message="the session's CSV differs from the token's")
    header, rows = read_csv_rows(token_reply.text)
    CHECKS.require(header == INVOICE_EXPORT_COLUMNS, message=f"CSV header {header}")
    invoice_rows = [row for row in rows if row["invoice_id"] == invoice["id"]]
    rows_by_kind: dict[str, list[dict[str, str]]] = {}
    for row in invoice_rows:
        rows_by_kind.setdefault(row["row_kind"], []).append(row)
    CHECKS.require(sorted(rows_by_kind) == ["invoice", "payment", "sweep"], message=f"row kinds {sorted(rows_by_kind)}")
    invoice_row = rows_by_kind["invoice"][0]
    CHECKS.require(invoice_row["invoice_status"] == "paid" and invoice_row["amount_due"] == invoice["amount_due"]
          and invoice_row["amount_received"] == invoice["amount_received"] and invoice_row["price_amount"] == "5.00"
          and invoice_row["price_currency"] == "USD" and invoice_row["chain_id"] == FORK_CHAIN_KEY
          and invoice_row["asset_symbol"] == "USDC"
          and invoice_row["order_id"] == invoice["order_id"] and invoice_row["note"] == invoice["note"]
          and invoice_row["paid_at"].endswith("Z") and invoice_row["occurred_at"] == invoice_row["invoice_created_at"],
          message=f"invoice row {invoice_row}")  # fmt: skip
    payment_row = rows_by_kind["payment"][0]
    payment = invoice["payments"][0]  # type: ignore[index]
    CHECKS.require(payment_row["row_status"] == "final" and payment_row["row_asset_symbol"] == "USDC"
          and payment_row["row_amount"] == invoice["amount_due"] and payment_row["from_address"] == payer_address
          and payment_row["to_address"] == invoice["deposit_address"]
          and payment_row["transaction_hash"] == payment["transaction_hash"]
          and payment_row["block_number"] == str(payment["block_number"]) and payment_row["asset_price_usd"] in {"1", ""}
          and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", payment_row["occurred_at"]) is not None,
          message=f"payment row {payment_row}")  # fmt: skip
    sweep_row = rows_by_kind["sweep"][0]
    CHECKS.require(sweep_row["row_status"] == "final" and sweep_row["row_amount"] == invoice["amount_due"]
          and sweep_row["to_address"] == invoice["destination_address"]
          and sweep_row["from_address"] == invoice["deposit_address"],
          message=f"sweep row {sweep_row}")  # fmt: skip
    other_invoice_rows = [row for row in rows if row["row_kind"] == "invoice" and row["invoice_id"] != invoice["id"]]
    formula_notes = [row["note"] for row in other_invoice_rows]
    CHECKS.require(formula_notes == [NEUTRALIZED_FORMULA_NOTE], message=f"formula note exported as {formula_notes}")
    # Its payer has picked no coin yet: the price is known, the network and the coin are blank.
    CHECKS.require(other_invoice_rows[0]["price_amount"] == "1.00" and other_invoice_rows[0]["chain_id"] == ""
          and other_invoice_rows[0]["asset_symbol"] == "", message=f"unpicked invoice row {other_invoice_rows[0]}")  # fmt: skip
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    empty_reply = await context.http_client.get(
        f"{API_URL}/invoices/export.csv", params={"created_from": future}, headers=bearer_headers
    )
    CHECKS.require(empty_reply.status_code == 200 and read_csv_rows(empty_reply.text)[1] == [],
          message=f"export from tomorrow: {empty_reply.status_code} {empty_reply.text[:200]}")  # fmt: skip
    return token_reply.text


async def send_sample_webhook_events(context: ForkStack, *, session_headers: dict[str, str]) -> dict[str, object]:
    """Every sample event type, then an unknown one (400); returns the first delivery view."""
    first_delivery: dict[str, object] = {}
    for event_type in SAMPLE_EVENT_TYPES:
        reply = await context.api.send_respecting_rate_limit(
            method="POST", url=f"{API_URL}/account/webhook/test-events",
            json={"event_type": event_type}, headers=session_headers,
        )  # fmt: skip
        CHECKS.require(
            reply.status_code == 202, message=f"test event {event_type}: {reply.status_code} {reply.text[:200]}"
        )
        first_delivery = first_delivery or reply.json()
    unknown_reply = await context.api.send_respecting_rate_limit(
        method="POST", url=f"{API_URL}/account/webhook/test-events",
        json={"event_type": "invoice.unknown"}, headers=session_headers,
    )  # fmt: skip
    CHECKS.require(unknown_reply.status_code == 400, message=f"unknown test event type: {unknown_reply.status_code}")
    return first_delivery


def read_webhook_record_invoice_id(record: dict[str, object]) -> str | None:
    """The id of the invoice in the delivery's ``data``; None for an event about something else."""
    invoice = json.loads(str(record["body"]))["data"].get("invoice")
    return str(invoice["id"]) if invoice is not None else None


async def check_sample_webhook_deliveries(
    context: ForkStack, *, webhook_secret: str, bearer_headers: dict[str, str], real_invoice_id: str
) -> dict[str, dict[str, object]]:
    """Each sample arrives signed and marked as a test; the real ``invoice.paid`` is not marked. Returns the sample
    bodies by type."""
    records = await context.webhook_receiver.wait_for_records(
        description="every sample event and the real invoice.paid",
        condition=lambda records: sum(1 for record in records
                                      if json.loads(str(record["body"])).get("is_test")) >= len(SAMPLE_EVENT_TYPES)
        and any(read_webhook_record_invoice_id(record) == real_invoice_id for record in records),
    )  # fmt: skip
    webhook_verifier = Webhook(webhook_secret)
    sample_bodies: dict[str, dict[str, object]] = {}
    for record in records:
        webhook_verifier.verify(str(record["body"]), dict(record["headers"]))  # type: ignore[call-overload]
        body = json.loads(str(record["body"]))
        webhook_id = str(record["headers"]["webhook-id"])  # type: ignore[index]
        if read_webhook_record_invoice_id(record) == real_invoice_id:
            CHECKS.require(
                set(body["data"]) == {"invoice"}, message=f"the real {body['type']} holds {sorted(body['data'])}"
            )
            CHECKS.require("is_test" not in body and not webhook_id.startswith("test_"),
                  message=f"the real {body['type']} is marked as a test")  # fmt: skip
            continue
        CHECKS.require(body.get("is_test") is True and webhook_id.startswith("test_"),
              message=f"sample {body['type']}: is_test {body.get('is_test')}, webhook-id {webhook_id}")  # fmt: skip
        sample_bodies[context.webhook_receiver.read_record_type(record)] = body
    CHECKS.require(
        sorted(sample_bodies) == sorted(SAMPLE_EVENT_TYPES), message=f"samples received: {sorted(sample_bodies)}"
    )
    CHECKS.require(sample_bodies["webhook.test"]["data"] == {"message": "A test event from pay-7331."},
          message=f"webhook.test data {sample_bodies['webhook.test']['data']}")  # fmt: skip
    for event_type, expected_status in SAMPLE_STATUS_BY_EVENT_TYPE.items():
        CHECKS.require(set(sample_bodies[event_type]["data"]) == {"invoice"},  # type: ignore[call-overload]
              message=f"sample {event_type} holds {sorted(sample_bodies[event_type]['data'])}")  # type: ignore[call-overload]  # fmt: skip
        sample_invoice = sample_bodies[event_type]["data"]["invoice"]  # type: ignore[index]
        CHECKS.require(sample_invoice["status"] == expected_status and sample_invoice["metadata"]["test"] is True  # type: ignore[index]
              and str(sample_invoice["id"]).startswith("inv_Test"),
              message=f"sample {event_type}: {sample_invoice['status']} {sample_invoice['id']}")  # fmt: skip
    # As a real paid invoice: its payment URI asks for nothing more. A late payment lists no payment row of its own,
    # only the sweep the rescan asked for.
    paid_sample: dict[str, object] = sample_bodies["invoice.paid"]["data"]["invoice"]  # type: ignore[index]
    CHECKS.require(str(paid_sample["payment_uri"]).endswith("&uint256=0") and paid_sample["amount_remaining"] == "0",
          message=f"paid sample payment_uri {paid_sample['payment_uri']}")  # fmt: skip
    late_sample: dict[str, object] = sample_bodies["invoice.late_payment"]["data"]["invoice"]  # type: ignore[index]
    CHECKS.require(late_sample["has_late_payment"] is True and late_sample["payments"] == []
          and late_sample["sweeps"] == [{"transaction_hash": None, "asset_symbol": None, "amount": None,
                                         "status": "pending"}],
          message=f"late payment sample {late_sample['payments']} {late_sample['sweeps']}")  # fmt: skip
    sample_invoice_id = str(paid_sample["id"])
    sample_read = await context.http_client.get(f"{API_URL}/invoices/{sample_invoice_id}", headers=bearer_headers)
    CHECKS.require(
        sample_read.status_code == 404, message=f"the sample invoice read {sample_read.status_code}, expected 404"
    )
    # A customer address sample: the address and the payment or sweep, as the real event's data.
    payment_sample: dict[str, object] = sample_bodies["deposit_address.payment_received"]["data"]  # type: ignore[assignment]
    stray_sample: dict[str, object] = sample_bodies["deposit_address.stray_payment"]["data"]  # type: ignore[assignment]
    failed_sample: dict[str, object] = sample_bodies["deposit_address.sweep_failed"]["data"]  # type: ignore[assignment]
    sample_address: dict[str, object] = payment_sample["deposit_address"]  # type: ignore[assignment]
    CHECKS.require(str(sample_address["id"]).startswith("sda_Test") and payment_sample["payment"]["is_credited"] is True  # type: ignore[index]
          and stray_sample["payment"]["uncredited_reason"] == "wrong_coin"  # type: ignore[index]
          and failed_sample["sweep"]["status"] == "failed"  # type: ignore[index]
          and failed_sample["deposit_address"]["is_sweep_blocked"] is True,  # type: ignore[index]
          message=f"customer address samples: {payment_sample} {stray_sample} {failed_sample}")  # fmt: skip
    sample_address_read = await context.http_client.get(
        f"{API_URL}/deposit-addresses/{sample_address['id']}", headers=bearer_headers
    )
    CHECKS.require(sample_address_read.status_code == 404,
          message=f"the sample customer address read {sample_address_read.status_code}, expected 404")  # fmt: skip
    return sample_bodies


async def capture_docs_requests(
    context: ForkStack, *, bearer_headers: dict[str, str], paid_invoice: dict[str, object]
) -> dict[str, object]:
    """The documented requests the scenario has not made yet, as the docs' examples send them."""
    minimal_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={"price": {"amount": "5", "currency": "USD"}}, headers=bearer_headers
    )
    CHECKS.require(
        minimal_reply.status_code == 201, message=f"docs create: {minimal_reply.status_code} {minimal_reply.text[:200]}"
    )
    minimal_invoice = minimal_reply.json()
    CHECKS.require(minimal_invoice["status"] == "awaiting_asset" or minimal_invoice["asset"] is not None,
          message=f"docs create status {minimal_invoice['status']}")  # fmt: skip
    CHECKS.require((minimal_invoice["chain"] is None) == (minimal_invoice["asset"] is None),
          message=f"docs create names {minimal_invoice['chain']} with coin {minimal_invoice['asset']}")  # fmt: skip
    chosen_reply = await context.api.send_respecting_rate_limit(
        method="POST", url=f"{API_URL}/public/invoices/{minimal_invoice['id']}/payment-option",
        json={"chain_id": FORK_CHAIN_KEY, "asset_symbol": "USDC"},
    )  # fmt: skip
    CHECKS.require(
        chosen_reply.status_code == 200,
        message=f"docs choose option: {chosen_reply.status_code} {chosen_reply.text[:200]}",
    )
    order_reply = await context.http_client.get(
        f"{API_URL}/invoices", params={"order_id": paid_invoice["order_id"]}, headers=bearer_headers
    )
    prefix_reply = await context.http_client.get(
        f"{API_URL}/invoices", params={"order_id_prefix": "customer-77:", "status": "paid"}, headers=bearer_headers
    )
    CHECKS.require([item["id"] for item in prefix_reply.json()["items"]] == [paid_invoice["id"]],
          message=f"order_id_prefix found {[item['id'] for item in prefix_reply.json()['items']]}")  # fmt: skip
    return {
        "create_invoice": minimal_invoice,
        "choose_payment_option": chosen_reply.json(),
        "find_order": order_reply.json(),
        "list_customer_invoices": prefix_reply.json(),
        "list_chains": (await context.http_client.get(f"{API_URL}/chains")).json(),
    }


# The docs show the first events of the token's event page, as they show the first CSV rows.
DOCUMENTED_EVENT_COUNT = 2


async def capture_merchant_route_docs_requests(
    context: ForkStack, *, bearer_headers: dict[str, str], expired_order_id: str, shop_order_id: str
) -> dict[str, object]:
    """The token's merchant routes (2026-10-21) as the docs' examples send them: cancel, replace an expired order,
    shop links with a per-invoice callback, the event list and a quantity link made and closed."""
    cancel_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={"price": {"amount": "5", "currency": "USD"}}, headers=bearer_headers
    )
    CHECKS.require(
        cancel_reply.status_code == 201,
        message=f"docs cancel create: {cancel_reply.status_code} {cancel_reply.text[:200]}",
    )
    cancelled_reply = await context.http_client.post(
        f"{API_URL}/invoices/{cancel_reply.json()['id']}/cancel", headers=bearer_headers
    )
    CHECKS.require(cancelled_reply.status_code == 200 and cancelled_reply.json()["status"] == "cancelled",
          message=f"docs cancel: {cancelled_reply.status_code} {cancelled_reply.text[:200]}")  # fmt: skip
    expired_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={"price": {"amount": "5", "currency": "USD"}, "order_id": expired_order_id},
        headers=bearer_headers,
    )  # fmt: skip
    CHECKS.require(expired_reply.status_code == 201, message=f"docs expired order create: {expired_reply.status_code}")
    await context.database.expire_invoice_now(invoice_id=str(expired_reply.json()["id"]), signed_out=True)
    replacing_reply = await context.http_client.post(
        f"{API_URL}/invoices",
        json={"price": {"amount": "5", "currency": "USD"}, "order_id": expired_order_id, "replace_expired": True},
        headers=bearer_headers,
    )
    CHECKS.require(replacing_reply.status_code == 201
          and replacing_reply.json()["replaces_invoice_id"] == expired_reply.json()["id"],
          message=f"docs replace: {replacing_reply.status_code} {replacing_reply.text[:200]}")  # fmt: skip
    shop_reply = await context.http_client.post(
        f"{API_URL}/invoices",
        json={"price": {"amount": "5", "currency": "USD"}, "order_id": shop_order_id,
              "return_url": "https://shop.example/cart",
              "success_url": "https://shop.example/thanks", "callback_url": "https://shop.example/pay-events"},
        headers=bearer_headers,
    )  # fmt: skip
    CHECKS.require(shop_reply.status_code == 201 and shop_reply.json()["callback_url"] == "https://shop.example/pay-events",
          message=f"docs shop links: {shop_reply.status_code} {shop_reply.text[:200]}")  # fmt: skip
    events_reply = await context.http_client.get(f"{API_URL}/events", params={"limit": "50"}, headers=bearer_headers)
    CHECKS.require(
        events_reply.status_code == 200, message=f"docs events: {events_reply.status_code} {events_reply.text[:200]}"
    )
    event_page = events_reply.json()
    for path, first_items in (
        ("/events", event_page["items"]),
        ("/invoices", (await context.http_client.get(f"{API_URL}/invoices", headers=bearer_headers)).json()["items"]),
    ):
        paged_items = await context.api.read_list_pages(path, headers=bearer_headers, limit=2, page_count=2)
        CHECKS.require([item["id"] for item in paged_items] == [item["id"] for item in first_items[:4]] and len(paged_items) == 4,
              message=f"{path} two at a time: {[item['id'] for item in paged_items]}")  # fmt: skip
    link_reply = await context.http_client.post(
        f"{API_URL}/payment-links",
        json={"price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC", "POL"]},
              "quantity": 10},
        headers=bearer_headers,
    )  # fmt: skip
    CHECKS.require(
        link_reply.status_code == 201, message=f"docs link create: {link_reply.status_code} {link_reply.text[:200]}"
    )
    closed_link_reply = await context.http_client.post(
        f"{API_URL}/payment-links/{link_reply.json()['id']}/close", headers=bearer_headers
    )
    CHECKS.require(closed_link_reply.status_code == 200, message=f"docs link close: {closed_link_reply.status_code}")
    return {
        "cancel_invoice": cancelled_reply.json(),
        "replace_expired_order": replacing_reply.json(),
        "shop_links_and_callback": shop_reply.json(),
        "list_invoice_events": {**event_page, "items": event_page["items"][:DOCUMENTED_EVENT_COUNT]},
        "create_payment_link": link_reply.json(),
        "close_payment_link": closed_link_reply.json(),
    }


async def scenario_merchant_operations(context: ForkStack) -> dict[str, object]:
    """Rates, the CSV export, sample webhook events and the docs' example responses, on a fresh account."""
    payout_address = Account.create().address
    rates = await check_rates(context)
    await context.webhook_receiver.start(receiver_environment={})
    try:
        merchant = await context.sign_up_merchant(payout_address)
        webhook_secret = merchant.webhook_secret
        bearer_headers, session_headers = merchant.bearer_headers, merchant.session_headers
        order_id = f"customer-77:order-{secrets.token_hex(4)}"
        create_reply = await context.http_client.post(
            f"{API_URL}/invoices",
            json={"price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]},
                  "order_id": order_id,
                  "note": "Premium plan, 1 month", "metadata": {"customer_id": 77}},
            headers=bearer_headers,
        )  # fmt: skip
        CHECKS.require(
            create_reply.status_code == 201, message=f"create: {create_reply.status_code} {create_reply.text[:200]}"
        )
        invoice_id = str(create_reply.json()["id"])
        payer_address = MERCHANT_OPERATIONS_PAYER.address
        # 5 USDC for the invoice, 5 for the docs' customer address.
        await context.chain.fund_with_usdc(payer_address, base_units=10 * USDC_BASE_UNITS)
        amount_base_units = context.chain.to_base_units(str(create_reply.json()["amount_due"]), decimals=6)
        await context.chain.wait_for_receipt(await context.chain.send_transaction(
            sender=payer_address, to=USDC_ADDRESS,
            data=context.chain.build_erc20_transfer_data(str(create_reply.json()["deposit_address"]), base_units=amount_base_units)))  # fmt: skip
        paid_invoice = await wait_for_token_invoice(context, invoice_id=invoice_id, bearer_headers=bearer_headers)
        # Made after the paid one, so the docs' first CSV lines stay that invoice's; its note is a formula.
        formula_reply = await context.http_client.post(
            f"{API_URL}/invoices", json={"price": {"amount": "1", "currency": "USD"}, "note": FORMULA_NOTE},
            headers=bearer_headers,
        )  # fmt: skip
        CHECKS.require(formula_reply.status_code == 201, message=f"formula note invoice: {formula_reply.status_code}")
        csv_text = await check_invoice_export(
            context, bearer_headers=bearer_headers, session_headers=session_headers, invoice=paid_invoice,
            payer_address=payer_address,
        )  # fmt: skip
        test_delivery = await send_sample_webhook_events(context, session_headers=session_headers)
        sample_bodies = await check_sample_webhook_deliveries(
            context, webhook_secret=webhook_secret, bearer_headers=bearer_headers, real_invoice_id=invoice_id
        )
        expired_order_id = f"order-{secrets.token_hex(4)}"
        shop_order_id = f"order-{secrets.token_hex(4)}"
        captured: dict[str, object] = {
            **await capture_docs_requests(context, bearer_headers=bearer_headers, paid_invoice=paid_invoice),
            **await capture_merchant_route_docs_requests(
                context, bearer_headers=bearer_headers, expired_order_id=expired_order_id, shop_order_id=shop_order_id
            ),
            **await StaticDepositAddresses(context, bearer_headers=bearer_headers).capture_docs_requests(
                payer_address=payer_address
            ),
            "read_invoice": paid_invoice,
            "list_rates": rates,
            "invoice_export_csv": "".join(csv_text.splitlines(keepends=True)[:4]),
            "test_webhook_event": test_delivery,
            "webhook_events": {event_type: sample_bodies[event_type] for event_type in SAMPLE_EVENT_TYPES},
        }
        docs_responses_path = DocsResponses(context).write(
            captured=captured,
            order_ids={order_id: "customer-77:order-1042", expired_order_id: "order-1042", shop_order_id: "order-1043"},
        )
        if len(await context.webhook_receiver.read_records()) < len(SAMPLE_EVENT_TYPES) + 1:
            raise AssertionError("the receiver lost deliveries")
        return {"invoice_id": invoice_id, "csv_rows": len(csv_text.splitlines()) - 1,
                "sample_event_types": sorted(sample_bodies), "docs_responses": str(docs_responses_path)}  # fmt: skip
    finally:
        await context.webhook_receiver.stop()


class MerchantOperationsScenarios:
    """The scenario of an account's own server."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(MERCHANT_OPERATIONS_PAYER)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_merchant_operations": partial(scenario_merchant_operations, self.stack),
        }
