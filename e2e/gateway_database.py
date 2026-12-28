"""The stack's Postgres, read and moved by hand where the API has no way to."""

import asyncio
import re
import time

from gateway_api import GatewayApi
from stack_compose import StackCompose


class GatewayDatabase:
    """Statements through ``psql`` in the stack's postgres container."""

    def __init__(self, compose: StackCompose, *, api: GatewayApi) -> None:
        self.compose = compose
        self.api = api

    async def run_sql(self, statement: str) -> str:
        """What psql prints for a statement: columns apart by ``|``, rows by line breaks, nothing else."""
        output = await self.compose.run("exec", "-T", "postgres", "psql", "-U", "pay", "-d", "pay", "-tAc", statement)
        return output.strip()

    async def expire_invoice_now(self, invoice_id: str, *, signed_out: bool = False) -> None:
        """Five minutes is the shortest lifetime: move the deadline and let the watcher expire it. ``signed_out`` reads
        the payer's view, for an invoice of an account other than the stack's own."""
        await self.run_sql(f"update invoices set expires_at = now() - interval '1 second' where id = '{invoice_id}'")  # noqa: S608
        await self.api.wait_for_invoice(
            invoice_id,
            description="expired",
            condition=lambda current: current["status"] == "expired",
            signed_out=signed_out,
        )

    async def read_account_event_types(self, invoice_id: str) -> list[str]:
        """The invoice's events in the order they were recorded (`account_events`, PLAN.md section 8.1)."""
        if not re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id):
            raise AssertionError(f"not an invoice id: {invoice_id!r}")
        rows = await self.run_sql(
            f"SELECT event_type FROM account_events WHERE invoice_id = '{invoice_id}' ORDER BY id"  # noqa: S608
        )
        return [row for row in rows.splitlines() if row]

    async def wait_for_account_events(self, invoice_id: str, *, expected_types: set[str]) -> list[str]:
        deadline = time.monotonic() + 60
        recorded_types = await self.read_account_event_types(invoice_id)
        while not expected_types <= set(recorded_types):
            if time.monotonic() > deadline:
                raise AssertionError(f"{invoice_id}: events {sorted(expected_types - set(recorded_types))} missing")
            await asyncio.sleep(1)
            recorded_types = await self.read_account_event_types(invoice_id)
        return recorded_types
