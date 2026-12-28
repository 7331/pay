"""Fork e2e scenario for invoice schedules, run by ``polygon_fork_flow.py``
after its own and alone with ``--scenario scenario_invoice_schedules``:

- A fresh account makes an API token and sets a webhook on /settings; its token makes a daily USDC schedule that
  starts tomorrow (no invoice yet), a second one with the same order id prefix is an error, and so is one with two ends.
- Time travel: the schedule's start is moved a day back in SQL, so its first period is due; the watcher makes exactly
  one invoice, its order id ``<prefix>-<YYYYMMDD>`` of the period's start, with the schedule's note and metadata, and
  ``schedule.invoice_created`` arrives at the webhook, signed, carrying the invoice and its URL.
- The schedule rewound by hand (its next period and attempt set back) is billed by nobody twice: the next passes see
  the period's invoice and move on, still one invoice and one event.
- The invoice is paid on the fork until paid and swept. The next period, moved due, makes the second invoice.
- Pause: a period moved due while paused makes nothing; resume bills from the next period still to come, not the one
  missed; cancel ends it, and a resume after is 400.
- A schedule with ``ends_after_invoice_count`` 1 makes its invoice at once and completes.
- The docs' example responses for the schedule routes are captured, anonymised and compared with the committed file
  (or written with ``PAY_E2E_WRITE_DOCS_RESPONSES=1``), as merchant_operations_scenarios.py does for its keys.
"""

import asyncio
from datetime import UTC, datetime, timedelta
import re
import secrets
import time

from docs_responses import DocsResponses
from eth_account import Account
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
import httpx
from json_documents import JSONDocuments

# The watcher's schedule pass runs every 15 s (backend/app/payments/invoice_schedules/runner_service.py): two passes.
TWO_SCHEDULE_PASSES_SECONDS = 35
SCHEDULED_INVOICE_CREATED = "schedule.invoice_created"
DOCS_ORDER_ID_PREFIX = "customer-77-premium"
INVOICE_SCHEDULE_ID_PATTERN = re.compile(r"sch_[1-9A-HJ-NP-Za-km-z]{22}")


class InvoiceSchedules:
    """Makes, reads and moves the schedules of the account whose bearer headers it is given."""

    def __init__(self, stack: ForkStack, *, bearer_headers: dict[str, str]) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.http_client = stack.http_client
        self.bearer_headers = bearer_headers
        self.url = f"{stack.api.url}/schedules"
        self.usdc_on_fork = {stack.chain.network.chain_key: ["USDC"]}
        self.documents = JSONDocuments()

    async def post(self, *, amount: str, **fields: object) -> httpx.Response:
        """The answer to a new schedule in USD. ``fields`` are the request's other fields by their own names."""
        return await self.http_client.post(
            self.url,
            json={"price": {"amount": amount, "currency": "USD"}, **fields},
            headers=self.bearer_headers,
        )

    async def read(self, invoice_schedule_id: str) -> dict[str, object]:
        reply = await self.http_client.get(f"{self.url}/{invoice_schedule_id}", headers=self.bearer_headers)
        self.checks.require(reply.status_code == 200, message=f"read schedule: {reply.status_code} {reply.text[:200]}")
        return reply.json()

    async def post_action(
        self, invoice_schedule_id: str, *, action: str, expected_status: int = 200
    ) -> dict[str, object]:
        reply = await self.http_client.post(f"{self.url}/{invoice_schedule_id}/{action}", headers=self.bearer_headers)
        self.checks.require(
            reply.status_code == expected_status, message=f"{action}: {reply.status_code} {reply.text[:200]}"
        )
        return reply.json()

    async def list_invoices(self, invoice_schedule_id: str) -> list[dict[str, object]]:
        reply = await self.http_client.get(f"{self.url}/{invoice_schedule_id}/invoices", headers=self.bearer_headers)
        self.checks.require(
            reply.status_code == 200, message=f"schedule invoices: {reply.status_code} {reply.text[:200]}"
        )
        return self.documents.read_objects(reply.json(), "items")

    async def wait_for_invoices(self, invoice_schedule_id: str, *, count: int) -> list[dict[str, object]]:
        """The schedule's invoices, newest first, once there are ``count``; one more than that is a failure."""
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while len(invoices := await self.list_invoices(invoice_schedule_id)) < count:
            self.checks.require(
                time.monotonic() < deadline,
                message=f"{invoice_schedule_id}: {len(invoices)} invoices, not {count}, in {SCENARIO_TIMEOUT_SECONDS} s; "
                f"schedule {await self.read(invoice_schedule_id)}",
            )
            await asyncio.sleep(1)
        self.checks.require(
            len(invoices) == count, message=f"{invoice_schedule_id}: {len(invoices)} invoices, expected exactly {count}"
        )
        return invoices

    async def wait_until_completed(self, invoice_schedule_id: str) -> dict[str, object]:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while (invoice_schedule := await self.read(invoice_schedule_id))["status"] != "completed":
            self.checks.require(
                time.monotonic() < deadline, message=f"one-invoice schedule not completed: {invoice_schedule}"
            )
            await asyncio.sleep(1)
        return invoice_schedule

    async def move_back(self, invoice_schedule_id: str, *, order_id_prefix: str, days: int) -> None:
        """Time travel: everything about the schedule happened ``days`` earlier, so its next period is due now: its
        start and next attempt, and its invoices' periods and the order ids named after them
        (``<prefix>-<YYYYMMDD>``)."""
        self.checks.require(
            INVOICE_SCHEDULE_ID_PATTERN.fullmatch(invoice_schedule_id) is not None,
            message=f"not a schedule id: {invoice_schedule_id}",
        )
        self.checks.require(
            re.fullmatch(r"[a-z0-9-]+", order_id_prefix) is not None, message=f"not a test prefix: {order_id_prefix}"
        )
        shift = f"interval '{days} day'"
        # One psql command string is one transaction (https://www.postgresql.org/docs/current/app-psql.html, -c): a
        # watcher pass between the two updates would read the billed invoice as the next period's and skip that period.
        # The schedule row goes first: its lock makes the watcher's SKIP LOCKED pass leave it alone until both are in.
        # The invoices move aside first (a thousand years back, the order id suffixed): the unique (account, order id)
        # and (schedule, period) indexes are checked row by row, so a day still held by the invoice before would
        # collide.
        aside = "interval '1000 years'"
        await self.stack.database.run_sql(
            f"update invoice_schedules set starts_at = starts_at - {shift}, "  # noqa: S608
            f"next_attempt_at = next_attempt_at - {shift} where id = '{invoice_schedule_id}'; "
            f"update invoices set order_id = order_id || '-moving', "
            f"invoice_schedule_period_start = invoice_schedule_period_start - {aside} "
            f"where invoice_schedule_id = '{invoice_schedule_id}'; "
            f"update invoices set invoice_schedule_period_start = "
            f"invoice_schedule_period_start + {aside} - {shift}, "
            f"order_id = '{order_id_prefix}-' || to_char((invoice_schedule_period_start + {aside} - {shift}) "
            f"at time zone 'UTC', 'YYYYMMDD') where invoice_schedule_id = '{invoice_schedule_id}'"
        )

    async def rewind_to_first_period(self, invoice_schedule_id: str) -> None:
        """Its next period back to the first one, its attempt due now."""
        await self.stack.database.run_sql(
            "update invoice_schedules set next_period_index = 0, next_attempt_at = now() - interval "  # noqa: S608
            f"'1 second' where id = '{invoice_schedule_id}'"
        )


class InvoiceScheduleScenarios:
    """The scenario of an invoice schedule."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.documents = JSONDocuments()
        self.payer = stack.accounts.create()

    async def scenario_invoice_schedules(self) -> dict[str, object]:
        """A schedule billed once per period, its webhook event, a paid scheduled invoice, pause, resume and cancel."""
        await self.stack.webhook_receiver.start(receiver_environment={})
        try:
            merchant = await self.stack.sign_up_merchant(Account.create().address)
            session_list = await self.stack.http_client.get(
                f"{self.stack.api.url}/schedules", headers=merchant.session_headers
            )
            self.checks.require(
                session_list.status_code == 200 and session_list.json() == {"items": [], "next_cursor": None},
                message=f"list by session: {session_list.status_code} {session_list.text[:200]}",
            )
            schedules = InvoiceSchedules(self.stack, bearer_headers=merchant.bearer_headers)
            action_captures, summary = await self.run_daily_schedule(schedules, webhook_secret=merchant.webhook_secret)
            documented_captures, order_ids = await self.run_documented_and_counted_schedules(schedules)
            docs_responses_path = DocsResponses(self.stack).write(
                captured={**documented_captures, **action_captures},
                order_ids={**order_ids, str(summary["order_id_prefix"]): "plan-77"},
                capture_name="invoice_schedules",
            )
            return {**summary, "docs_responses": str(docs_responses_path)}
        finally:
            await self.stack.webhook_receiver.stop()

    async def run_daily_schedule(
        self, schedules: InvoiceSchedules, *, webhook_secret: str
    ) -> tuple[dict[str, object], dict[str, object]]:
        """The daily schedule's life up to its cancel; returns its docs captures and a summary."""
        order_id_prefix = f"plan-{secrets.token_hex(4)}"
        invoice_schedule = await self.create_daily_schedule(schedules, order_id_prefix=order_id_prefix)
        schedule_id = str(invoice_schedule["id"])
        await self.check_request_errors(schedules, order_id_prefix=order_id_prefix)
        self.checks.require(await schedules.list_invoices(schedule_id) == [], message="an invoice before the start")

        await schedules.move_back(schedule_id, order_id_prefix=order_id_prefix, days=1)
        first_invoice = (await schedules.wait_for_invoices(schedule_id, count=1))[0]
        self.check_scheduled_invoice(first_invoice, invoice_schedule=invoice_schedule, order_id_prefix=order_id_prefix)
        webhook_body = await self.check_invoice_created_webhook(first_invoice, webhook_secret=webhook_secret)
        await self.check_rewound_schedule(schedules, schedule_id=schedule_id, first_invoice_id=str(first_invoice["id"]))

        await self.stack.chain.fund_with_usdc(
            self.payer.address, base_units=20 * self.stack.chain.network.usdc_base_units
        )
        await self.pay_scheduled_invoice(first_invoice, bearer_headers=schedules.bearer_headers)

        await schedules.move_back(schedule_id, order_id_prefix=order_id_prefix, days=1)
        first_invoice = await self.stack.api.read_invoice(str(first_invoice["id"]), headers=schedules.bearer_headers)
        invoices = await schedules.wait_for_invoices(schedule_id, count=2)
        second_invoice = invoices[0]
        self.check_scheduled_invoice(second_invoice, invoice_schedule=invoice_schedule, order_id_prefix=order_id_prefix)
        self.checks.require(
            second_invoice["order_id"] != first_invoice["order_id"] and invoices[1]["id"] == first_invoice["id"],
            message=f"invoices {[invoice['order_id'] for invoice in invoices]}",
        )
        paged_invoices = await self.stack.api.read_list_pages(
            f"/schedules/{schedule_id}/invoices", headers=schedules.bearer_headers, limit=1, page_count=3
        )
        self.checks.require(
            [invoice["id"] for invoice in paged_invoices] == [invoice["id"] for invoice in invoices],
            message=f"the schedule's invoices read one by one: {[invoice['order_id'] for invoice in paged_invoices]}",
        )
        action_captures = await self.check_pause_resume_and_cancel(
            schedules, schedule_id=schedule_id, order_id_prefix=order_id_prefix
        )
        await self.check_remade_schedule_is_rejected(
            schedules, schedule_id=schedule_id, order_id_prefix=order_id_prefix
        )
        return action_captures, {
            "daily_schedule_id": schedule_id,
            "invoice_ids": [invoice["id"] for invoice in invoices],
            "webhook_type": webhook_body["type"],
            "order_id_prefix": order_id_prefix,
        }

    async def create_daily_schedule(self, schedules: InvoiceSchedules, *, order_id_prefix: str) -> dict[str, object]:
        """The daily schedule, starting tomorrow."""
        starts_at = datetime.now(UTC) + timedelta(days=1)
        create_reply = await schedules.post(
            amount="5",
            accepted_assets=schedules.usdc_on_fork,
            interval="daily",
            starts_at=starts_at.isoformat(),
            order_id_prefix=order_id_prefix,
            note="Premium plan, daily",
            metadata={"customer_id": 77},
        )
        self.checks.require(
            create_reply.status_code == 201,
            message=f"create schedule: {create_reply.status_code} {create_reply.text[:300]}",
        )
        invoice_schedule = create_reply.json()
        self.checks.require(
            invoice_schedule["status"] == "active"
            and invoice_schedule["created_invoice_count"] == 0
            and datetime.fromisoformat(str(invoice_schedule["next_period_start"])) == starts_at,
            message=f"new schedule {invoice_schedule}",
        )
        return invoice_schedule

    async def check_request_errors(self, schedules: InvoiceSchedules, *, order_id_prefix: str) -> None:
        taken_reply = await schedules.post(
            amount="5", accepted_assets=schedules.usdc_on_fork, interval="weekly", order_id_prefix=order_id_prefix
        )
        self.checks.require(
            taken_reply.status_code == 400 and taken_reply.json()["detail"] == "order_id_prefix_used_by_schedule",
            message=f"repeated prefix: {taken_reply.status_code} {taken_reply.text[:200]}",
        )
        two_ends_reply = await schedules.post(
            amount="5",
            interval="weekly",
            ends_after_invoice_count=3,
            ends_at=(datetime.now(UTC) + timedelta(days=30)).isoformat(),
        )
        self.checks.require(
            two_ends_reply.status_code == 400,
            message=f"two ends: {two_ends_reply.status_code} {two_ends_reply.text[:200]}",
        )
        unknown_reply = await self.stack.http_client.get(
            f"{schedules.url}/sch_{'1' * 22}", headers=schedules.bearer_headers
        )
        self.checks.require(
            unknown_reply.status_code == 404 and unknown_reply.json()["detail"] == "schedule_not_found",
            message=f"unknown schedule: {unknown_reply.status_code}",
        )

    def check_scheduled_invoice(
        self, invoice: dict[str, object], *, invoice_schedule: dict[str, object], order_id_prefix: str
    ) -> None:
        period_start = datetime.fromisoformat(str(invoice["schedule_period_start"]))
        expected_order_id = f"{order_id_prefix}-{period_start.astimezone(UTC):%Y%m%d}"
        self.checks.require(
            invoice["schedule_id"] == invoice_schedule["id"]
            and invoice["order_id"] == expected_order_id
            and invoice["note"] == invoice_schedule["note"]
            and invoice["metadata"] == invoice_schedule["metadata"]
            and invoice["status"] == "awaiting_payment"
            and self.documents.read_value(invoice, "asset", "symbol") == "USDC"
            and str(invoice["url"]).endswith(f"/i/{invoice['id']}"),
            message=f"scheduled invoice {invoice['id']}: {invoice['order_id']} {invoice['status']}",
        )

    async def check_invoice_created_webhook(
        self, invoice: dict[str, object], *, webhook_secret: str
    ) -> dict[str, object]:
        """The invoice's one ``schedule.invoice_created``, signed, with the invoice and its URL; returns its body."""
        webhook_receiver = self.stack.webhook_receiver

        def select_this_invoice_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
            return [
                record
                for record in webhook_receiver.select_records(records, event_type=SCHEDULED_INVOICE_CREATED)
                if self.documents.read_value(webhook_receiver.read_body(record), "data", "invoice", "id")
                == invoice["id"]
            ]

        records = await webhook_receiver.wait_for_records(
            description=f"{SCHEDULED_INVOICE_CREATED} for {invoice['id']}",
            condition=lambda records: bool(select_this_invoice_records(records)),
        )
        matching = select_this_invoice_records(records)
        self.checks.require(
            len(matching) == 1, message=f"{len(matching)} {SCHEDULED_INVOICE_CREATED} deliveries for {invoice['id']}"
        )
        webhook_receiver.check_signatures(matching, webhook_secret=webhook_secret)
        body = webhook_receiver.read_body(matching[0])
        webhook_data = self.documents.read_object(body, "data")
        webhook_invoice = self.documents.read_object(webhook_data, "invoice")
        self.checks.require(
            "is_test" not in body
            and set(webhook_data) == {"invoice"}
            and webhook_invoice["url"] == invoice["url"]
            and webhook_invoice["schedule_id"] == invoice["schedule_id"],
            message=f"{SCHEDULED_INVOICE_CREATED} body {str(body)[:300]}",
        )
        return body

    async def check_rewound_schedule(
        self, schedules: InvoiceSchedules, *, schedule_id: str, first_invoice_id: str
    ) -> None:
        """Rewound by hand to the period already billed: the passes find the period's invoice and move on."""
        await schedules.rewind_to_first_period(schedule_id)
        await asyncio.sleep(TWO_SCHEDULE_PASSES_SECONDS)
        await schedules.wait_for_invoices(schedule_id, count=1)
        rewound = await schedules.read(schedule_id)
        self.checks.require(
            rewound["created_invoice_count"] == 1
            and datetime.fromisoformat(str(rewound["next_period_start"])) > datetime.now(UTC),
            message=f"rewound schedule {rewound}",
        )
        event_types = await self.stack.database.read_account_event_types(first_invoice_id)
        self.checks.require(
            event_types.count(SCHEDULED_INVOICE_CREATED) == 1, message=f"events of the first invoice: {event_types}"
        )

    async def pay_scheduled_invoice(self, invoice: dict[str, object], *, bearer_headers: dict[str, str]) -> None:
        """Sends the invoice's USDC to its deposit and waits until it is paid and its sweep final."""
        chain = self.stack.chain
        await chain.pay_usdc(
            str(invoice["deposit_address"]),
            sender=self.payer.address,
            base_units=chain.to_base_units(str(invoice["amount_due"]), decimals=6),
        )
        await self.stack.api.wait_for_invoice(
            str(invoice["id"]),
            description="paid and swept",
            condition=self.stack.api.is_paid_and_swept,
            headers=bearer_headers,
        )

    async def check_pause_resume_and_cancel(
        self, schedules: InvoiceSchedules, *, schedule_id: str, order_id_prefix: str
    ) -> dict[str, object]:
        """A period due while paused makes nothing, a resume bills none missed, a cancel is final; returns the docs
        captures of the three."""
        paused = await schedules.post_action(schedule_id, action="pause")
        self.checks.require(
            paused["status"] == "paused" and paused["next_period_start"] is None, message=f"paused {paused}"
        )
        await schedules.post_action(schedule_id, action="pause")
        await schedules.move_back(schedule_id, order_id_prefix=order_id_prefix, days=1)
        await asyncio.sleep(TWO_SCHEDULE_PASSES_SECONDS)
        await schedules.wait_for_invoices(schedule_id, count=2)
        resumed = await schedules.post_action(schedule_id, action="resume")
        self.checks.require(
            resumed["status"] == "active"
            and datetime.fromisoformat(str(resumed["next_period_start"])) > datetime.now(UTC),
            message=f"resumed {resumed}",
        )
        await asyncio.sleep(TWO_SCHEDULE_PASSES_SECONDS)
        await schedules.wait_for_invoices(schedule_id, count=2)
        cancelled = await schedules.post_action(schedule_id, action="cancel")
        self.checks.require(
            cancelled["status"] == "cancelled" and cancelled["ended_at"] is not None, message=f"cancelled {cancelled}"
        )
        resume_error = await schedules.post_action(schedule_id, action="resume", expected_status=400)
        self.checks.require(
            resume_error["detail"] == "schedule_cancelled", message=f"resume after cancel {resume_error}"
        )
        await schedules.post_action(schedule_id, action="cancel")
        return {"pause_schedule": paused, "resume_schedule": resumed, "cancel_schedule": cancelled}

    async def check_remade_schedule_is_rejected(
        self, schedules: InvoiceSchedules, *, schedule_id: str, order_id_prefix: str
    ) -> None:
        # Remade with the cancelled one's prefix, its first period on a day the cancelled one billed: that order id is
        # taken, so that is an error rather than losing its first invoice. Reread: the moves above renamed the invoices.
        newest_billed_invoice = (await schedules.list_invoices(schedule_id))[0]
        remade_reply = await schedules.post(
            amount="5",
            accepted_assets=schedules.usdc_on_fork,
            interval="weekly",
            order_id_prefix=order_id_prefix,
            starts_at=str(newest_billed_invoice["schedule_period_start"]),
        )
        self.checks.require(
            remade_reply.status_code == 400 and remade_reply.json()["detail"] == "order_id_prefix_used_by_invoice",
            message=f"remade on a billed day: {remade_reply.status_code} {remade_reply.text[:200]}",
        )

    async def run_documented_and_counted_schedules(
        self, schedules: InvoiceSchedules
    ) -> tuple[dict[str, object], dict[str, str]]:
        """The docs' monthly schedule (its first invoice at once) and a one-invoice schedule that completes; returns the
        docs captures and the order ids to anonymise."""
        docs_prefix = f"{DOCS_ORDER_ID_PREFIX}-{secrets.token_hex(4)}"
        create_reply = await schedules.post(
            amount="5",
            accepted_assets=schedules.usdc_on_fork,
            interval="monthly",
            order_id_prefix=docs_prefix,
            ends_after_invoice_count=12,
        )
        self.checks.require(
            create_reply.status_code == 201,
            message=f"docs schedule: {create_reply.status_code} {create_reply.text[:300]}",
        )
        docs_schedule_id = str(create_reply.json()["id"])
        docs_invoices = await schedules.wait_for_invoices(docs_schedule_id, count=1)
        counted_id = await self.check_one_invoice_schedule(schedules)
        await self.check_schedule_list(schedules, newest_schedule_ids=[counted_id, docs_schedule_id])
        docs_order_id = str(docs_invoices[0]["order_id"])
        return (
            {
                "create_schedule": create_reply.json(),
                "read_schedule": await schedules.read(docs_schedule_id),
                "list_schedule_invoices": {"items": docs_invoices, "next_cursor": None},
            },
            {docs_order_id: f"{DOCS_ORDER_ID_PREFIX}-20261020", docs_prefix: DOCS_ORDER_ID_PREFIX},
        )

    async def check_one_invoice_schedule(self, schedules: InvoiceSchedules) -> str:
        """A schedule that ends after one invoice makes it at once and completes; its id."""
        counted_reply = await schedules.post(
            amount="1", accepted_assets=schedules.usdc_on_fork, interval="weekly", ends_after_invoice_count=1
        )
        self.checks.require(
            counted_reply.status_code == 201,
            message=f"counted schedule: {counted_reply.status_code} {counted_reply.text[:300]}",
        )
        counted_id = str(counted_reply.json()["id"])
        counted_invoice = (await schedules.wait_for_invoices(counted_id, count=1))[0]
        counted = await schedules.wait_until_completed(counted_id)
        self.checks.require(
            counted["created_invoice_count"] == 1
            and counted["next_period_start"] is None
            and str(counted_invoice["order_id"]).startswith(f"{counted_id}-"),
            message=f"completed schedule {counted}",
        )
        return counted_id

    async def check_schedule_list(self, schedules: InvoiceSchedules, *, newest_schedule_ids: list[str]) -> None:
        list_reply = await self.stack.http_client.get(schedules.url, headers=schedules.bearer_headers)
        listed = list_reply.json()["items"]
        self.checks.require(
            [item["id"] for item in listed[:2]] == newest_schedule_ids,
            message=f"the list does not start with the newest schedules: {[item['id'] for item in listed]}",
        )
        paged_schedules = await self.stack.api.read_list_pages(
            "/schedules", headers=schedules.bearer_headers, limit=1, page_count=len(listed) + 1
        )
        self.checks.require(
            [item["id"] for item in paged_schedules] == [item["id"] for item in listed],
            message=f"the list read one by one: {[item['id'] for item in paged_schedules]}",
        )
