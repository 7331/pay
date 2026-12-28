"""Fork e2e scenarios of ``polygon_fork_flow.py``: an operation's outcome and its invoice effect commit together."""

import asyncio
import time

from eth_account import Account
from fork_stack import ForkStack
from invoice_refunds import InvoiceRefunds
from json_documents import JsonDocuments
from settlement_records import SettlementRecords
from watcher_container import WatcherContainer

# PUSH1 0 PUSH1 0 REVERT: every call to the destination with this code reverts.
ALWAYS_REVERTING_CODE = "0x60006000fd"


class FailedResolveScenarios:
    """The watcher, made to fail between the two, leaves neither; restarted without the failure, it applies both once."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.database = stack.database
        self.compose = stack.compose
        self.watcher = WatcherContainer(stack)
        self.records = SettlementRecords(stack)
        self.refunds = InvoiceRefunds(stack)
        self.documents = JsonDocuments()
        self.refund_payer = stack.accounts.create()
        self.abandoned_refund_payer = stack.accounts.create()
        self.sweep_payer = stack.accounts.create()

    async def scenario_refund_final_applied_once_after_a_failed_resolve(self) -> dict[str, object]:
        """A refund's ``final`` and its ``invoice.refunded`` commit together (2026-10-12): with the watcher failing every
        time between the two, the refund stays ``mined`` and no event is recorded; restarted without the failure, the
        refund goes final and ``invoice.refunded`` is recorded exactly once."""
        payer = self.refund_payer.address
        await self.watcher.restart_with_resolve_failures("refund:final")
        try:
            invoice = await self.api.create_invoice(
                amount="2",
                currency=self.network.native_symbol,
                asset_symbols=[self.network.native_symbol],
                destination_address=self.stack.operator_destination_address,
                note="e2e refund final after a failed resolve",
            )
            invoice_id = str(invoice["id"])
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=payer, to=str(invoice["deposit_address"]), value_wei=40 * self.network.native_unit_wei
                ),
            )
            payer_balance_before = await self.chain.read_native_balance(payer)  # the refund waits for finality
            operation_id = await self.records.wait_for_operation_id(invoice_id, kind="refund")
            failures = await self.watcher.wait_for_injected_resolve_failure(operation_id, timeout_seconds=180)
            await asyncio.sleep(4)  # a few more failing passes
            status_while_failing = await self.records.read_operation_status(operation_id)
            self.checks.require(
                status_while_failing == "mined",
                message=f"refund {operation_id} is {status_while_failing} while its resolve fails",
            )
            self.checks.require(
                await self.records.count_account_events(invoice_id, event_type="invoice.refunded") == 0,
                message="invoice.refunded recorded while the refund's resolve rolled back",
            )
            # Ten failed passes in a row alert the operator at the next alert check (once a minute).
            step_failing_alert_seconds = await self.records.wait_for_operator_alert(
                f"operation_step_failing:{operation_id}", timeout_seconds=150
            )
        finally:
            await self.watcher.restart_with_resolve_failures("")
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final refund", condition=self.api.is_last_refund_final
        )
        await self.database.wait_for_account_events(invoice_id, expected_types={"invoice.refunded"})
        await asyncio.sleep(5)  # a few more ticks: nothing applied twice
        refunded_events = await self.records.count_account_events(invoice_id, event_type="invoice.refunded")
        self.checks.require(refunded_events == 1, message=f"invoice.refunded recorded {refunded_events} times")
        self.checks.require(
            await self.records.count_operations(invoice_id, kind="refund") == 1, message="not exactly one refund"
        )
        refunded_wei = await self.chain.read_native_balance(payer) - payer_balance_before
        self.checks.require(
            refunded_wei == 38 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, expected 38 {self.network.native_symbol}",
        )
        return {
            "invoice_id": invoice_id,
            "operation_id": operation_id,
            "failed_resolves_logged": failures,
            "status_while_failing": status_while_failing,
            "step_failing_alert_seconds": step_failing_alert_seconds,
            "refunds": invoice["refunds"],
            "account_events": await self.database.read_account_event_types(invoice_id),
        }

    async def scenario_refund_needs_owner_applied_once_after_a_failed_resolve(self) -> dict[str, object]:
        """A refund's ``needs_owner`` and its ``refund.needs_owner`` commit together (2026-10-12): with the watcher failing
        between the two, the abandoned refund stays ``broadcast`` with no event; restarted without the failure, it waits
        for the owner and ``refund.needs_owner`` is recorded exactly once."""
        payer = self.abandoned_refund_payer
        await self.watcher.restart_with_resolve_failures("refund:needs_owner")
        try:
            abandoned = await self.refunds.abandon_automatic_attempt(
                payer=payer, note="e2e needs_owner after a failed resolve"
            )
            invoice_id, operation_id = abandoned.invoice_id, abandoned.operation_id
            # The watcher decides NONCE_TAKEN_ELSEWHERE_AFTER (5 min) after its newest attempt.
            failures = await self.watcher.wait_for_injected_resolve_failure(operation_id, timeout_seconds=420)
            await asyncio.sleep(4)
            status_while_failing = await self.records.read_operation_status(operation_id)
            self.checks.require(
                status_while_failing == "broadcast",
                message=f"refund {operation_id} is {status_while_failing} while its resolve fails",
            )
            self.checks.require(
                await self.records.count_account_events(invoice_id, event_type="refund.needs_owner") == 0,
                message="refund.needs_owner recorded while the refund's resolve rolled back",
            )
        finally:
            await self.watcher.restart_with_resolve_failures("")
        await self.api.wait_for_invoice(
            invoice_id,
            description="needs_owner",
            condition=lambda current: self.documents.read_value(current, "refunds", -1, "status") == "needs_owner",
        )
        await self.database.wait_for_account_events(invoice_id, expected_types={"refund.needs_owner"})
        await asyncio.sleep(5)
        needs_owner_events = await self.records.count_account_events(invoice_id, event_type="refund.needs_owner")
        self.checks.require(needs_owner_events == 1, message=f"refund.needs_owner recorded {needs_owner_events} times")
        # Free the reserved amount, so the float is whole for what follows.
        exit_code, output = await self.compose.run_operator_cli(
            "refunds", "mark-unpaid", operation_id, "--nonce-taken-by", abandoned.nonce_taking_hash
        )
        self.checks.require(exit_code == 0 and "is now failed" in output, message=f"mark-unpaid: {output[-400:]}")
        return {
            "invoice_id": invoice_id,
            "operation_id": operation_id,
            "failed_resolves_logged": failures,
            "status_while_failing": status_while_failing,
            "account_events": await self.database.read_account_event_types(invoice_id),
        }

    async def scenario_sweep_failure_applied_once_after_a_failed_resolve(self) -> dict[str, object]:
        """A sweep's ``failed`` and its ``sweep_blocked`` plus ``invoice.sweep_failed`` commit together (2026-10-12): the
        destination reverts on receipt, so the sweep's estimate reverts; with the watcher failing between the two, the
        sweep stays ``pending`` with no event and no second sweep; restarted without the failure, it fails once, the
        invoice is blocked and ``invoice.sweep_failed`` is recorded exactly once."""
        payer = self.sweep_payer.address
        reverting_destination = Account.create().address
        await self.chain.call("anvil_setCode", reverting_destination, ALWAYS_REVERTING_CODE)
        await self.watcher.restart_with_resolve_failures("sweep:failed")
        try:
            invoice = await self.api.create_invoice(
                amount="2",
                currency=self.network.native_symbol,
                asset_symbols=[self.network.native_symbol],
                destination_address=reverting_destination,
                allow_contract_destination=True,
                note="e2e sweep failure after a failed resolve",
            )
            invoice_id = str(invoice["id"])
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=payer, to=str(invoice["deposit_address"]), value_wei=2 * self.network.native_unit_wei
                ),
            )
            operation_id = await self.records.wait_for_operation_id(invoice_id, kind="sweep")
            failures = await self.watcher.wait_for_injected_resolve_failure(operation_id, timeout_seconds=180)
            await asyncio.sleep(4)
            status_while_failing = await self.records.read_operation_status(operation_id)
            self.checks.require(
                status_while_failing == "pending",
                message=f"sweep {operation_id} is {status_while_failing} while its resolve fails",
            )
            self.checks.require(
                not await self.records.read_invoice_flag(invoice_id, condition="sweep_blocked"),
                message="sweep_blocked set on a rollback",
            )
            self.checks.require(
                await self.records.count_account_events(invoice_id, event_type="invoice.sweep_failed") == 0,
                message="invoice.sweep_failed recorded while the sweep's resolve rolled back",
            )
        finally:
            await self.watcher.restart_with_resolve_failures("")
        deadline = time.monotonic() + 120
        while await self.records.read_operation_status(operation_id) != "failed":
            self.checks.require(
                time.monotonic() < deadline, message=f"sweep {operation_id} did not fail after the restart"
            )
            await asyncio.sleep(1)
        await self.database.wait_for_account_events(invoice_id, expected_types={"invoice.sweep_failed"})
        await asyncio.sleep(5)  # a few more ticks: blocked, so no second sweep and no second event
        self.checks.require(
            await self.records.read_invoice_flag(invoice_id, condition="sweep_blocked"),
            message="the failed sweep left sweep_blocked unset",
        )
        sweep_failed_events = await self.records.count_account_events(invoice_id, event_type="invoice.sweep_failed")
        self.checks.require(
            sweep_failed_events == 1, message=f"invoice.sweep_failed recorded {sweep_failed_events} times"
        )
        sweep_count = await self.records.count_operations(invoice_id, kind="sweep")
        self.checks.require(sweep_count == 1, message=f"{sweep_count} sweeps recorded for a blocked invoice")
        return {
            "invoice_id": invoice_id,
            "operation_id": operation_id,
            "failed_resolves_logged": failures,
            "status_while_failing": status_while_failing,
            "account_events": await self.database.read_account_event_types(invoice_id),
        }
