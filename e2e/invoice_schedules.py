"""Invoice schedules (PLAN.md section 18) through the API and the stack's database."""

import asyncio
import re
import time

from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
import httpx
from json_documents import JSONDocuments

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
        invoices = await self.list_invoices(invoice_schedule_id)
        while len(invoices) < count:
            self.checks.require(
                time.monotonic() < deadline,
                message=f"{invoice_schedule_id}: {len(invoices)} invoices, not {count}, in {SCENARIO_TIMEOUT_SECONDS} s; "
                f"schedule {await self.read(invoice_schedule_id)}",
            )
            await asyncio.sleep(1)
            invoices = await self.list_invoices(invoice_schedule_id)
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
