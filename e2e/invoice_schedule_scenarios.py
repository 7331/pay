"""Fork e2e scenario for invoice schedules (2026-10-21; PLAN.md sections 12 and 17), run by ``polygon_fork_flow.py``
after its own and alone with ``--scenario scenario_invoice_schedules``:

- A fresh account makes an API token and sets a webhook on /settings; its token makes a daily USDC schedule that
  starts tomorrow (no invoice yet), a second one with the same order id prefix is refused, and one with two ends too.
- Time travel: the schedule's start is moved a day back in SQL, so its first period is due; the watcher makes exactly
  one invoice, its order id ``<prefix>-<YYYYMMDD>`` of the period's start, with the schedule's note and metadata, and
  ``schedule.invoice_created`` arrives at the webhook, signed, carrying the invoice and its URL.
- The schedule rewound by hand (its next period and attempt set back) is billed by nobody twice: the next passes see
  the period's invoice and move on, still one invoice and one event.
- The invoice is paid on the fork until paid and swept. The next period, moved due, makes the second invoice.
- Pause: a period moved due while paused makes nothing; resume bills from the next period still to come, not the one
  missed; cancel ends it, and a resume after is 409.
- A schedule with ``ends_after_invoice_count`` 1 makes its invoice at once and completes.
- The docs' example responses for the schedule routes are captured, anonymised and compared with the committed file
  (or written with ``PAY_E2E_WRITE_DOCS_RESPONSES=1``), as merchant_operations_scenarios.py does for its keys.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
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

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
API_URL = ADDRESSES.api_url
FORK_CHAIN_KEY = NETWORK.chain_key
USDC_ADDRESS = NETWORK.usdc_address
USDC_BASE_UNITS = NETWORK.usdc_base_units

INVOICE_SCHEDULE_PAYER = Account.create()
INVOICE_SCHEDULE_ID_PATTERN = re.compile(r"sch_[1-9A-HJ-NP-Za-km-z]{22}")
# The watcher's schedule pass runs every 15 s (backend/app/payments/invoice_schedules/runner_service.py): two passes.
TWO_SCHEDULE_PASSES_SECONDS = 35
SCHEDULED_INVOICE_CREATED = "schedule.invoice_created"
DOCS_ORDER_ID_PREFIX = "customer-77-premium"


async def move_schedule_back(context: ForkStack, invoice_schedule_id: str, *, order_id_prefix: str, days: int) -> None:
    """Time travel: everything about the schedule happened ``days`` earlier, so its next period is due now: its start
    and next attempt, and its invoices' periods and the order ids named after them (``<prefix>-<YYYYMMDD>``)."""
    CHECKS.require(
        INVOICE_SCHEDULE_ID_PATTERN.fullmatch(invoice_schedule_id) is not None,
        message=f"not a schedule id: {invoice_schedule_id}",
    )
    CHECKS.require(
        re.fullmatch(r"[a-z0-9-]+", order_id_prefix) is not None, message=f"not a test prefix: {order_id_prefix}"
    )
    shift = f"interval '{days} day'"
    # One psql command string is one transaction (https://www.postgresql.org/docs/current/app-psql.html, -c): a
    # watcher pass between the two updates would read the billed invoice as the next period's and skip that period.
    # The schedule row goes first: its lock makes the watcher's SKIP LOCKED pass leave it alone until both are in.
    # The invoices move aside first (a thousand years back, the order id suffixed): the unique (account, order id) and
    # (schedule, period) indexes are checked row by row, so a day still held by the invoice before would collide.
    aside = "interval '1000 years'"
    await context.database.run_sql(f"update invoice_schedules set starts_at = starts_at - {shift}, "  # noqa: S608
                     f"next_attempt_at = next_attempt_at - {shift} where id = '{invoice_schedule_id}'; "
                     f"update invoices set order_id = order_id || '-moving', "
                     f"invoice_schedule_period_start = invoice_schedule_period_start - {aside} "
                     f"where invoice_schedule_id = '{invoice_schedule_id}'; "
                     f"update invoices set invoice_schedule_period_start = "
                     f"invoice_schedule_period_start + {aside} - {shift}, "
                     f"order_id = '{order_id_prefix}-' || to_char((invoice_schedule_period_start + {aside} - {shift}) "
                     f"at time zone 'UTC', 'YYYYMMDD') where invoice_schedule_id = '{invoice_schedule_id}'")  # fmt: skip


async def read_schedule(context: ForkStack, invoice_schedule_id: str, *, headers: dict[str, str]) -> dict[str, object]:
    reply = await context.http_client.get(f"{API_URL}/schedules/{invoice_schedule_id}", headers=headers)
    CHECKS.require(reply.status_code == 200, message=f"read schedule: {reply.status_code} {reply.text[:200]}")
    return reply.json()


async def list_schedule_invoices(
    context: ForkStack, invoice_schedule_id: str, *, headers: dict[str, str]
) -> list[dict[str, object]]:
    reply = await context.http_client.get(f"{API_URL}/schedules/{invoice_schedule_id}/invoices", headers=headers)
    CHECKS.require(reply.status_code == 200, message=f"schedule invoices: {reply.status_code} {reply.text[:200]}")
    return reply.json()["items"]


async def wait_for_schedule_invoices(
    context: ForkStack, invoice_schedule_id: str, *, headers: dict[str, str], count: int
) -> list[dict[str, object]]:
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    invoices = await list_schedule_invoices(context, invoice_schedule_id, headers=headers)
    while len(invoices) < count:
        CHECKS.require(time.monotonic() < deadline,
              message=f"{invoice_schedule_id}: {len(invoices)} invoices, not {count}, in {SCENARIO_TIMEOUT_SECONDS} s; "
              f"schedule {await read_schedule(context, invoice_schedule_id, headers=headers)}")  # fmt: skip
        await asyncio.sleep(1)
        invoices = await list_schedule_invoices(context, invoice_schedule_id, headers=headers)
    CHECKS.require(
        len(invoices) == count, message=f"{invoice_schedule_id}: {len(invoices)} invoices, expected exactly {count}"
    )
    return invoices


async def post_schedule_action(
    context: ForkStack, invoice_schedule_id: str, *, action: str, headers: dict[str, str], expected_status: int = 200
) -> dict[str, object]:
    reply = await context.http_client.post(f"{API_URL}/schedules/{invoice_schedule_id}/{action}", headers=headers)
    CHECKS.require(reply.status_code == expected_status, message=f"{action}: {reply.status_code} {reply.text[:200]}")
    return reply.json()


def check_scheduled_invoice(
    invoice: dict[str, object], *, invoice_schedule: dict[str, object], order_id_prefix: str
) -> None:
    period_start = datetime.fromisoformat(str(invoice["schedule_period_start"]))
    expected_order_id = f"{order_id_prefix}-{period_start.astimezone(UTC):%Y%m%d}"
    CHECKS.require(invoice["schedule_id"] == invoice_schedule["id"] and invoice["order_id"] == expected_order_id
          and invoice["note"] == invoice_schedule["note"] and invoice["metadata"] == invoice_schedule["metadata"]
          and invoice["status"] == "awaiting_payment" and invoice["asset"]["symbol"] == "USDC"  # type: ignore[index]
          and str(invoice["url"]).endswith(f"/i/{invoice['id']}"),
          message=f"scheduled invoice {invoice['id']}: {invoice['order_id']} {invoice['status']}")  # fmt: skip


async def pay_scheduled_invoice(context: ForkStack, invoice: dict[str, object], *, headers: dict[str, str]) -> None:
    """Sends the invoice's USDC to its deposit and waits until it is paid and its sweep final."""
    await context.chain.wait_for_receipt(await context.chain.send_transaction(
        sender=INVOICE_SCHEDULE_PAYER.address, to=USDC_ADDRESS,
        data=context.chain.build_erc20_transfer_data(str(invoice["deposit_address"]),
                                       base_units=context.chain.to_base_units(str(invoice["amount_due"]), decimals=6))))  # fmt: skip
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while True:
        current = (await context.http_client.get(f"{API_URL}/invoices/{invoice['id']}", headers=headers)).json()
        sweeps = current.get("sweeps") or []
        if current["status"] == "paid" and sweeps and sweeps[-1]["status"] == "final":
            return
        CHECKS.require(time.monotonic() < deadline, message=f"{invoice['id']}: not paid and swept, {current['status']}")
        await asyncio.sleep(1)


async def check_schedule_refusals(context: ForkStack, *, headers: dict[str, str], order_id_prefix: str) -> None:
    taken_reply = await context.http_client.post(
        f"{API_URL}/schedules",
        json={"price": {"amount": "5", "currency": "USD"},
              "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "interval": "weekly",
              "order_id_prefix": order_id_prefix},
        headers=headers,
    )  # fmt: skip
    CHECKS.require(taken_reply.status_code == 409 and taken_reply.json()["code"] == "order_id_prefix_taken",
          message=f"repeated prefix: {taken_reply.status_code} {taken_reply.text[:200]}")  # fmt: skip
    two_ends_reply = await context.http_client.post(
        f"{API_URL}/schedules",
        json={"price": {"amount": "5", "currency": "USD"}, "interval": "weekly", "ends_after_invoice_count": 3,
              "ends_at": (datetime.now(UTC) + timedelta(days=30)).isoformat()},
        headers=headers,
    )  # fmt: skip
    CHECKS.require(
        two_ends_reply.status_code == 400, message=f"two ends: {two_ends_reply.status_code} {two_ends_reply.text[:200]}"
    )
    unknown_reply = await context.http_client.get(f"{API_URL}/schedules/sch_{'1' * 22}", headers=headers)
    CHECKS.require(unknown_reply.status_code == 404 and unknown_reply.json()["code"] == "schedule_not_found",
          message=f"unknown schedule: {unknown_reply.status_code}")  # fmt: skip


async def check_schedule_invoice_created_webhook(
    context: ForkStack, *, webhook_secret: str, invoice: dict[str, object]
) -> dict[str, object]:
    records = await context.webhook_receiver.wait_for_records(
        description=f"{SCHEDULED_INVOICE_CREATED} for {invoice['id']}",
        condition=lambda records: any(context.webhook_receiver.read_record_type(record) == SCHEDULED_INVOICE_CREATED
                                      and json.loads(str(record["body"]))["data"]["invoice"]["id"] == invoice["id"]
                                      for record in records),
    )  # fmt: skip
    webhook_verifier = Webhook(webhook_secret)
    matching = [record for record in records if context.webhook_receiver.read_record_type(record) == SCHEDULED_INVOICE_CREATED
                and json.loads(str(record["body"]))["data"]["invoice"]["id"] == invoice["id"]]  # fmt: skip
    CHECKS.require(
        len(matching) == 1, message=f"{len(matching)} {SCHEDULED_INVOICE_CREATED} deliveries for {invoice['id']}"
    )
    webhook_verifier.verify(str(matching[0]["body"]), dict(matching[0]["headers"]))  # type: ignore[call-overload]
    body = json.loads(str(matching[0]["body"]))
    CHECKS.require("is_test" not in body and set(body["data"]) == {"invoice"}
          and body["data"]["invoice"]["url"] == invoice["url"]
          and body["data"]["invoice"]["schedule_id"] == invoice["schedule_id"],
          message=f"{SCHEDULED_INVOICE_CREATED} body {str(body)[:300]}")  # fmt: skip
    return body


async def run_daily_schedule(
    context: ForkStack, *, headers: dict[str, str], webhook_secret: str
) -> tuple[dict[str, object], dict[str, object]]:
    """The daily schedule's life up to its cancel; returns its docs captures and a summary."""
    order_id_prefix = f"plan-{secrets.token_hex(4)}"
    starts_at = datetime.now(UTC) + timedelta(days=1)
    create_reply = await context.http_client.post(
        f"{API_URL}/schedules",
        json={"price": {"amount": "5", "currency": "USD"},
              "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "interval": "daily",
              "starts_at": starts_at.isoformat(), "order_id_prefix": order_id_prefix, "note": "Premium plan, daily",
              "metadata": {"customer_id": 77}},
        headers=headers,
    )  # fmt: skip
    CHECKS.require(
        create_reply.status_code == 201,
        message=f"create schedule: {create_reply.status_code} {create_reply.text[:300]}",
    )
    invoice_schedule = create_reply.json()
    schedule_id = str(invoice_schedule["id"])
    CHECKS.require(invoice_schedule["status"] == "active" and invoice_schedule["created_invoice_count"] == 0
          and datetime.fromisoformat(str(invoice_schedule["next_period_start"])) == starts_at,
          message=f"new schedule {invoice_schedule}")  # fmt: skip
    await check_schedule_refusals(context, headers=headers, order_id_prefix=order_id_prefix)
    CHECKS.require(
        await list_schedule_invoices(context, schedule_id, headers=headers) == [], message="an invoice before the start"
    )

    await move_schedule_back(context, schedule_id, order_id_prefix=order_id_prefix, days=1)
    first_invoice = (await wait_for_schedule_invoices(context, schedule_id, headers=headers, count=1))[0]
    check_scheduled_invoice(first_invoice, invoice_schedule=invoice_schedule, order_id_prefix=order_id_prefix)
    webhook_body = await check_schedule_invoice_created_webhook(
        context, webhook_secret=webhook_secret, invoice=first_invoice
    )

    # Rewound by hand: its next period back to the billed one, its attempt due now. The passes find the period's
    # invoice and move on.
    await context.database.run_sql("update invoice_schedules set next_period_index = 0, next_attempt_at = now() - interval "  # noqa: S608
                     f"'1 second' where id = '{schedule_id}'")  # fmt: skip
    await asyncio.sleep(TWO_SCHEDULE_PASSES_SECONDS)
    await wait_for_schedule_invoices(context, schedule_id, headers=headers, count=1)
    rewound = await read_schedule(context, schedule_id, headers=headers)
    CHECKS.require(rewound["created_invoice_count"] == 1
          and datetime.fromisoformat(str(rewound["next_period_start"])) > datetime.now(UTC),
          message=f"rewound schedule {rewound}")  # fmt: skip
    event_types = await context.database.read_account_event_types(str(first_invoice["id"]))
    CHECKS.require(
        event_types.count(SCHEDULED_INVOICE_CREATED) == 1, message=f"events of the first invoice: {event_types}"
    )

    await context.chain.fund_with_usdc(INVOICE_SCHEDULE_PAYER.address, base_units=20 * USDC_BASE_UNITS)
    await pay_scheduled_invoice(context, first_invoice, headers=headers)

    await move_schedule_back(context, schedule_id, order_id_prefix=order_id_prefix, days=1)
    first_invoice = (await context.http_client.get(f"{API_URL}/invoices/{first_invoice['id']}", headers=headers)).json()
    invoices = await wait_for_schedule_invoices(context, schedule_id, headers=headers, count=2)
    second_invoice = invoices[0]
    check_scheduled_invoice(second_invoice, invoice_schedule=invoice_schedule, order_id_prefix=order_id_prefix)
    CHECKS.require(second_invoice["order_id"] != first_invoice["order_id"] and invoices[1]["id"] == first_invoice["id"],
          message=f"invoices {[invoice['order_id'] for invoice in invoices]}")  # fmt: skip
    paged_invoices = await context.api.read_list_pages(
        f"/schedules/{schedule_id}/invoices", headers=headers, limit=1, page_count=3
    )
    CHECKS.require([invoice["id"] for invoice in paged_invoices] == [invoice["id"] for invoice in invoices],
          message=f"the schedule's invoices read one by one: {[invoice['order_id'] for invoice in paged_invoices]}")  # fmt: skip

    paused = await post_schedule_action(context, schedule_id, action="pause", headers=headers)
    CHECKS.require(paused["status"] == "paused" and paused["next_period_start"] is None, message=f"paused {paused}")
    await post_schedule_action(context, schedule_id, action="pause", headers=headers)
    await move_schedule_back(context, schedule_id, order_id_prefix=order_id_prefix, days=1)
    await asyncio.sleep(TWO_SCHEDULE_PASSES_SECONDS)
    await wait_for_schedule_invoices(context, schedule_id, headers=headers, count=2)
    resumed = await post_schedule_action(context, schedule_id, action="resume", headers=headers)
    CHECKS.require(resumed["status"] == "active"
          and datetime.fromisoformat(str(resumed["next_period_start"])) > datetime.now(UTC),
          message=f"resumed {resumed}")  # fmt: skip
    await asyncio.sleep(TWO_SCHEDULE_PASSES_SECONDS)
    await wait_for_schedule_invoices(context, schedule_id, headers=headers, count=2)
    cancelled = await post_schedule_action(context, schedule_id, action="cancel", headers=headers)
    CHECKS.require(
        cancelled["status"] == "cancelled" and cancelled["ended_at"] is not None, message=f"cancelled {cancelled}"
    )
    refused_resume = await post_schedule_action(
        context, schedule_id, action="resume", headers=headers, expected_status=409
    )
    CHECKS.require(refused_resume["code"] == "schedule_state_conflict", message=f"resume after cancel {refused_resume}")
    await post_schedule_action(context, schedule_id, action="cancel", headers=headers)
    # Remade with the cancelled one's prefix, its first period on a day the cancelled one billed: that order id is
    # taken, so it is refused rather than losing its first invoice. Reread: the moves above renamed the invoices.
    newest_billed_invoice = (await list_schedule_invoices(context, schedule_id, headers=headers))[0]
    remade_reply = await context.http_client.post(
        f"{API_URL}/schedules",
        json={"price": {"amount": "5", "currency": "USD"},
              "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "interval": "weekly",
              "order_id_prefix": order_id_prefix, "starts_at": str(newest_billed_invoice["schedule_period_start"])},
        headers=headers,
    )  # fmt: skip
    CHECKS.require(remade_reply.status_code == 409 and remade_reply.json()["code"] == "order_id_prefix_taken",
          message=f"remade on a billed day: {remade_reply.status_code} {remade_reply.text[:200]}")  # fmt: skip
    return (
        {"pause_schedule": paused, "resume_schedule": resumed, "cancel_schedule": cancelled},
        {"daily_schedule_id": schedule_id, "invoice_ids": [invoice["id"] for invoice in invoices],
         "webhook_type": webhook_body["type"], "order_id_prefix": order_id_prefix},
    )  # fmt: skip


async def run_documented_and_counted_schedules(
    context: ForkStack, *, headers: dict[str, str]
) -> tuple[dict[str, object], dict[str, str]]:
    """The docs' monthly schedule (its first invoice at once) and a one-invoice schedule that completes; returns the
    docs captures and the order ids to anonymise."""
    docs_prefix = f"{DOCS_ORDER_ID_PREFIX}-{secrets.token_hex(4)}"
    create_reply = await context.http_client.post(
        f"{API_URL}/schedules",
        json={"price": {"amount": "5", "currency": "USD"},
              "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "interval": "monthly",
              "order_id_prefix": docs_prefix, "ends_after_invoice_count": 12},
        headers=headers,
    )  # fmt: skip
    CHECKS.require(
        create_reply.status_code == 201, message=f"docs schedule: {create_reply.status_code} {create_reply.text[:300]}"
    )
    docs_schedule_id = str(create_reply.json()["id"])
    docs_invoices = await wait_for_schedule_invoices(context, docs_schedule_id, headers=headers, count=1)
    counted_reply = await context.http_client.post(
        f"{API_URL}/schedules",
        json={"price": {"amount": "1", "currency": "USD"},
              "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "interval": "weekly",
              "ends_after_invoice_count": 1},
        headers=headers,
    )  # fmt: skip
    CHECKS.require(
        counted_reply.status_code == 201,
        message=f"counted schedule: {counted_reply.status_code} {counted_reply.text[:300]}",
    )
    counted_id = str(counted_reply.json()["id"])
    counted_invoice = (await wait_for_schedule_invoices(context, counted_id, headers=headers, count=1))[0]
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while (counted := await read_schedule(context, counted_id, headers=headers))["status"] != "completed":
        CHECKS.require(time.monotonic() < deadline, message=f"one-invoice schedule not completed: {counted}")
        await asyncio.sleep(1)
    CHECKS.require(counted["created_invoice_count"] == 1 and counted["next_period_start"] is None
          and str(counted_invoice["order_id"]).startswith(f"{counted_id}-"),
          message=f"completed schedule {counted}")  # fmt: skip
    listed = (await context.http_client.get(f"{API_URL}/schedules", headers=headers)).json()["items"]
    CHECKS.require([item["id"] for item in listed[:2]] == [counted_id, docs_schedule_id],
          message=f"the list does not start with the newest schedules: {[item['id'] for item in listed]}")  # fmt: skip
    paged_schedules = await context.api.read_list_pages(
        "/schedules", headers=headers, limit=1, page_count=len(listed) + 1
    )
    CHECKS.require([item["id"] for item in paged_schedules] == [item["id"] for item in listed],
          message=f"the list read one by one: {[item['id'] for item in paged_schedules]}")  # fmt: skip
    docs_order_id = str(docs_invoices[0]["order_id"])
    return (
        {
            "create_schedule": create_reply.json(),
            "read_schedule": await read_schedule(context, docs_schedule_id, headers=headers),
            "list_schedule_invoices": {"items": docs_invoices, "next_cursor": None},
        },
        {docs_order_id: f"{DOCS_ORDER_ID_PREFIX}-20261020", docs_prefix: DOCS_ORDER_ID_PREFIX},
    )


async def scenario_invoice_schedules(context: ForkStack) -> dict[str, object]:
    """A schedule billed once per period, its webhook event, a paid scheduled invoice, pause, resume and cancel."""
    await context.webhook_receiver.start(receiver_environment={})
    try:
        merchant = await context.sign_up_merchant(Account.create().address)
        webhook_secret = merchant.webhook_secret
        bearer_headers, session_headers = merchant.bearer_headers, merchant.session_headers
        session_list = await context.http_client.get(f"{API_URL}/schedules", headers=session_headers)
        CHECKS.require(session_list.status_code == 200 and session_list.json() == {"items": [], "next_cursor": None},
              message=f"list by session: {session_list.status_code} {session_list.text[:200]}")  # fmt: skip
        action_captures, summary = await run_daily_schedule(
            context, headers=bearer_headers, webhook_secret=webhook_secret
        )
        documented_captures, order_ids = await run_documented_and_counted_schedules(context, headers=bearer_headers)
        docs_responses_path = DocsResponses(context).write(
            captured={**documented_captures, **action_captures},
            order_ids={**order_ids, str(summary["order_id_prefix"]): "plan-77"},
            capture_name="invoice_schedules",
        )  # fmt: skip
        return {**summary, "docs_responses": str(docs_responses_path)}
    finally:
        await context.webhook_receiver.stop()


class InvoiceScheduleScenarios:
    """The scenario of an invoice schedule."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(INVOICE_SCHEDULE_PAYER)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_invoice_schedules": partial(scenario_invoice_schedules, self.stack),
        }
