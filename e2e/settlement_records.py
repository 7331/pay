"""What the watcher recorded about an invoice's settlement."""

import asyncio
import time

from fork_stack import ForkStack


class SettlementRecords:
    """Reads the operations, flags, events and operator alerts of an invoice from the stack's database."""

    def __init__(self, stack: ForkStack) -> None:
        self.checks = stack.checks
        self.database = stack.database

    async def count_operations(self, invoice_id: str, *, kind: str) -> int:
        statement = f"SELECT count(*) FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = '{kind}'"  # noqa: S608
        return int(await self.database.run_sql(statement))

    async def read_operation_status(self, operation_id: str) -> str:
        return await self.database.run_sql(f"SELECT status FROM outgoing_operations WHERE id = {int(operation_id)}")  # noqa: S608

    async def age_attempts(self, operation_id: str) -> None:
        """Move the operation's attempts past NONCE_TAKEN_ELSEWHERE_AFTER (5 min), which the watcher otherwise waits out
        from the newest one before it decides that another transaction took the nonce."""
        await self.database.run_sql(
            f"UPDATE outgoing_attempts SET created_at = created_at - interval '6 minutes' WHERE operation_id = {int(operation_id)}"  # noqa: S608
        )

    async def wait_for_operation_id(self, invoice_id: str, *, kind: str) -> str:
        deadline = time.monotonic() + 120
        while not (
            operation_id := await self.database.run_sql(
                f"SELECT id FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = '{kind}' ORDER BY id LIMIT 1",  # noqa: S608
            )
        ):
            self.checks.require(time.monotonic() < deadline, message=f"{invoice_id}: no {kind} recorded")
            await asyncio.sleep(1)
        return operation_id

    async def read_invoice_flag(self, invoice_id: str, *, condition: str) -> bool:
        """Whether the invoice's row meets ``condition``, written in SQL."""
        return await self.database.run_sql(f"SELECT {condition} FROM invoices WHERE id = '{invoice_id}'") == "t"  # noqa: S608

    async def count_account_events(self, invoice_id: str, *, event_type: str) -> int:
        return (await self.database.read_account_event_types(invoice_id)).count(event_type)

    async def count_operator_alerts(self, *, alert_kind: str, invoice_id: str) -> int:
        statement = (
            "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL "  # noqa: S608
            f"AND data->>'kind' = '{alert_kind}' AND data->>'invoice_id' = '{invoice_id}'"
        )
        return int(await self.database.run_sql(statement))

    async def wait_for_operator_alert(self, problem_key: str, *, timeout_seconds: float) -> float:
        """Seconds until an ``operator.alert`` with ``problem_key`` is recorded on the operator account."""
        statement = (
            "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL "  # noqa: S608
            f"AND data->>'problem_key' = '{problem_key}'"
        )
        started = time.monotonic()
        while int(await self.database.run_sql(statement)) == 0:
            self.checks.require(
                time.monotonic() - started < timeout_seconds, message=f"no operator.alert {problem_key}"
            )
            await asyncio.sleep(2)
        return round(time.monotonic() - started, 1)
