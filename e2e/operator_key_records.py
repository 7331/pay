"""What an e2e stack recorded of its operator keys."""

from fork_stack import ForkStack

# The maintenance step runs once a minute; a little over two of them.
MAINTENANCE_WAIT_SECONDS = 150


class OperatorKeyRecords:
    """Reads the operator keys' states, operations and alerts from the stack's database."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.database = stack.database

    async def read_key_state(self, address: str) -> tuple[str, str]:
        """(id, status) of the key's ``operator_key_states`` row; ("", "") without one."""
        row = await self.database.run_sql(
            f"SELECT id, status FROM operator_key_states WHERE operator_address = '{address}'",  # noqa: S608
        )
        key_id, _, status = row.partition("|")
        return key_id, status

    async def count_operator_alerts(self, problem_key: str) -> int:
        statement = (
            "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL "  # noqa: S608
            f"AND data->>'problem_key' = '{problem_key}'"
        )
        return int(await self.database.run_sql(statement))

    async def read_sweep_operator_addresses(self, invoice_ids: list[str]) -> dict[str, str]:
        """Invoice id to the key its last sweep was signed by."""
        quoted = ", ".join(f"'{invoice_id}'" for invoice_id in invoice_ids)
        rows = await self.database.run_sql(
            "SELECT DISTINCT ON (invoice_id) invoice_id, operator_address FROM outgoing_operations "  # noqa: S608
            f"WHERE kind = 'sweep' AND invoice_id IN ({quoted}) ORDER BY invoice_id, id DESC",
        )
        return dict(row.split("|") for row in rows.splitlines() if row)

    async def read_last_operation_id(self) -> int:
        return int(await self.database.run_sql("SELECT coalesce(max(id), 0) FROM outgoing_operations"))

    async def count_top_ups(self, recipient_address: str, *, asset_symbol: str, after_id: int) -> int:
        return int(
            await self.database.run_sql(
                f"SELECT count(*) FROM outgoing_operations WHERE kind = 'top_up' AND asset_symbol = '{asset_symbol}' "  # noqa: S608
                f"AND recipient_address = '{recipient_address}' AND id > {after_id}",
            )
        )

    async def wait_for_final_top_up(self, recipient_address: str, *, asset_symbol: str, after_id: int) -> str:
        """The newest final top-up that filled ``recipient_address``, whichever key sent it."""
        return await self.stack.checks.wait_until(
            description=f"final {asset_symbol} top-up",
            read=lambda: self.database.run_sql(
                "SELECT id FROM outgoing_operations WHERE kind = 'top_up' AND status = 'final' "  # noqa: S608
                f"AND recipient_address = '{recipient_address}' AND asset_symbol = '{asset_symbol}' AND id > {after_id} "
                "ORDER BY id DESC LIMIT 1",
            ),
            timeout_seconds=MAINTENANCE_WAIT_SECONDS,
        )

    async def wait_for_final_treasury_return(self, operator_address: str, *, asset_symbol: str) -> int:
        """The base units a retired key sent back to the treasury Safe, once that is final."""
        amount = await self.stack.checks.wait_until(
            description=f"{asset_symbol} return",
            read=lambda: self.database.run_sql(
                "SELECT amount_base_units FROM outgoing_operations WHERE kind = 'treasury_return' AND status = 'final' "  # noqa: S608
                f"AND operator_address = '{operator_address}' AND asset_symbol = '{asset_symbol}'",
            ),
            timeout_seconds=240,
        )
        return int(amount)

    async def sum_final_top_ups(self, asset_symbol: str, *, after_id: int) -> int:
        """The base units the treasury Safe sent out in top-ups of every key."""
        return int(
            await self.database.run_sql(
                "SELECT coalesce(sum(amount_base_units), 0) FROM outgoing_operations "  # noqa: S608
                f"WHERE chain_key = '{self.stack.chain.network.chain_key}' AND kind = 'top_up' AND status = 'final' "
                f"AND asset_symbol = '{asset_symbol}' AND id > {after_id}",
            )
        )
