"""Fork e2e scenarios of ``polygon_fork_flow.py``: automatic refunds that cannot go out at once."""

import asyncio
import time

from fork_stack import ForkStack
from json_documents import JSONDocuments
from settlement_records import SettlementRecords
from watcher_container import WatcherContainer

# The price cache's 30 s lifetime (payments/price_quotes) plus a margin: after it no copy of a good price is left.
PRICE_CACHE_SECONDS = 35
# PUSH1 0 PUSH1 0 REVERT: every call to the feed with this code reverts.
ALWAYS_REVERTING_CODE = "0x60006000fd"


class DeferredRefundScenarios:
    """Refunds that wait for a price or for the sender of the money, then go out exactly once."""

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
        self.documents = JSONDocuments()
        self.stray_payer = stack.accounts.create()
        self.overpaying_payer = stack.accounts.create()
        self.unseen_payer = stack.accounts.create()
        self.late_found_payer = stack.accounts.create()

    def are_stray_payments_final(self, invoice: dict[str, object]) -> bool:
        stray_payments = self.documents.read_objects(invoice, "stray_payments")
        return bool(stray_payments) and all(stray["is_final"] for stray in stray_payments)

    async def scenario_refunds_wait_for_a_price_then_go_once(self) -> dict[str, object]:
        """A missing price defers an automatic refund, never drops it (2026-10-12, after a wrong-coin refund silently never
        fired): with the POL feed reverting, wrong-coin POL on a USDC invoice and a POL overpay go final with no refund
        and a WARNING deferral, and the overpaid deposit is swept and the invoice closed; with the feed back, the
        watcher's per-tick pass sends each back, exactly once."""
        stray_payer = self.stray_payer.address
        overpay_payer = self.overpaying_payer.address
        stray_invoice = await self.api.create_invoice(
            amount="1",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=self.stack.operator_destination_address,
            note="e2e stray refund waits for a price",
        )
        overpay_invoice = await self.api.create_invoice(
            amount="1",
            currency="USD",
            asset_symbols=[self.network.native_symbol],
            destination_address=self.stack.operator_destination_address,
            note="e2e overpay refund waits for a price",
        )
        stray_invoice_id, overpay_invoice_id = str(stray_invoice["id"]), str(overpay_invoice["id"])
        # The fork's block times trail the wall clock, so the payment's block would predate its quote and no price at all
        # would credit it (a credit without a price waits too); start the quote earlier so the quote values it.
        await self.database.run_sql(
            f"UPDATE price_quotes SET created_at = now() - interval '10 minutes' WHERE invoice_id = '{overpay_invoice_id}'",  # noqa: S608
        )
        stray_wei = 20 * self.network.native_unit_wei
        overpay_wei = (
            self.chain.to_base_units(str(overpay_invoice["amount_due"]), decimals=18)
            + 20 * self.network.native_unit_wei
        )
        # One feed reverting fails the whole price read.
        original_feed_code = str(await self.chain.call("eth_getCode", self.network.native_usd_feed_address, "latest"))
        await self.chain.call("anvil_setCode", self.network.native_usd_feed_address, ALWAYS_REVERTING_CODE)
        try:
            await asyncio.sleep(PRICE_CACHE_SECONDS)
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=stray_payer, to=str(stray_invoice["deposit_address"]), value_wei=stray_wei
                ),
            )
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=overpay_payer, to=str(overpay_invoice["deposit_address"]), value_wei=overpay_wei
                ),
            )
            await self.api.wait_for_invoice(
                stray_invoice_id,
                description="final stray payment",
                condition=self.are_stray_payments_final,
            )
            await self.api.wait_for_invoice(
                overpay_invoice_id, description="overpaid and swept", condition=self.api.is_last_sweep_final
            )
            deadline = time.monotonic() + 30
            while not await self.records.read_invoice_flag(overpay_invoice_id, condition="closed_at IS NOT NULL"):
                self.checks.require(
                    time.monotonic() < deadline, message="the overpaid invoice did not close after its sweep"
                )
                await asyncio.sleep(1)
            await asyncio.sleep(5)  # a few more ticks: nothing may fire while no price is readable
            stray_invoice = await self.api.read_invoice(stray_invoice_id)
            overpay_invoice = await self.api.read_invoice(overpay_invoice_id)
            self.checks.require(
                overpay_invoice["status"] == "overpaid",
                message=f"status {overpay_invoice['status']}, expected overpaid",
            )
            for invoice_id in (stray_invoice_id, overpay_invoice_id):
                self.checks.require(
                    await self.records.count_operations(invoice_id, kind="refund") == 0,
                    message=f"{invoice_id}: a refund without a price",
                )
                self.checks.require(
                    await self.records.read_invoice_flag(
                        invoice_id, condition="automatic_refund_deferred_since IS NOT NULL"
                    ),
                    message=f"{invoice_id}: no deferral recorded",
                )
            stray_handling = self.documents.read_value(stray_invoice, "stray_payments", 0, "refund_handling")
            self.checks.require(
                stray_handling == "automatic", message=f"stray refund_handling {stray_handling} without a price"
            )
            offer_reason = self.documents.read_value(overpay_invoice, "refund_offer", "unavailable_reason")
            self.checks.require(
                offer_reason == "refund_in_progress",
                message=f"overpay refund_offer.unavailable_reason {offer_reason} without a price",
            )
            warned_invoice_ids = {
                record["invoice_id"]
                for record in await self.watcher.read_log_records(
                    message="Automatic refund not decided for want of a price; the watcher decides it again every tick"
                )
            }
            self.checks.require(
                {stray_invoice_id, overpay_invoice_id} <= warned_invoice_ids,
                message=f"no WARNING deferral logged for both invoices; warned for {warned_invoice_ids}",
            )
        finally:
            await self.chain.call("anvil_setCode", self.network.native_usd_feed_address, original_feed_code)
        stray_payer_balance = await self.chain.read_native_balance(stray_payer)
        overpay_payer_balance = await self.chain.read_native_balance(overpay_payer)
        stray_invoice = await self.api.wait_for_invoice(
            stray_invoice_id, description="final stray refund", condition=self.api.is_last_refund_final
        )
        overpay_invoice = await self.api.wait_for_invoice(
            overpay_invoice_id, description="final overpay refund", condition=self.api.is_last_refund_final
        )
        await asyncio.sleep(5)  # a few more ticks: the per-tick pass must not send a second refund
        stray_refunded_wei = await self.chain.read_native_balance(stray_payer) - stray_payer_balance
        overpay_refunded_wei = await self.chain.read_native_balance(overpay_payer) - overpay_payer_balance
        self.checks.require(
            stray_refunded_wei == stray_wei,
            message=f"stray payer got {stray_refunded_wei} wei back, expected {stray_wei}",
        )
        overpay_refund_amount = str(self.documents.read_value(overpay_invoice, "refunds", 0, "amount"))
        overpay_refund_wei = self.chain.to_base_units(overpay_refund_amount, decimals=18)
        self.checks.require(
            overpay_refunded_wei == overpay_refund_wei
            and 19 * self.network.native_unit_wei < overpay_refund_wei < 21 * self.network.native_unit_wei,
            message=f"overpay payer got {overpay_refunded_wei} wei back, the refund says {overpay_refund_wei}",
        )
        for invoice_id in (stray_invoice_id, overpay_invoice_id):
            self.checks.require(
                await self.records.count_operations(invoice_id, kind="refund") == 1,
                message=f"{invoice_id}: not exactly one refund",
            )
            self.checks.require(
                await self.records.read_invoice_flag(invoice_id, condition="automatic_refund_deferred_since IS NULL"),
                message=f"{invoice_id}: still marked deferred after its refund",
            )
        decided_records = await self.watcher.read_log_records(
            message="Deferred automatic refund decided once a price was readable"
        )
        return {
            "stray_invoice": stray_invoice_id,
            "overpay_invoice": overpay_invoice_id,
            "stray_refunded_wei": stray_refunded_wei,
            "overpay_refunded_wei": overpay_refunded_wei,
            "stray_refunds": stray_invoice["refunds"],
            "overpay_refunds": overpay_invoice["refunds"],
            "decided_after_deferral": decided_records,
        }

    async def scenario_stray_payment_past_the_block_scan_then_attributed(self) -> dict[str, object]:
        """Native money the watcher's block scan cannot reach (it reads at most 200 blocks back) is recorded with no sender
        and handed to the owner (`owner_settles`, "Needs you" on /activity), never silently kept; once the operator
        proves its transaction the row is attributed and the per-sender refund goes out once (2026-10-12)."""
        payer = self.unseen_payer.address
        invoice = await self.api.create_invoice(
            amount="1",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=self.stack.operator_destination_address,
            note="e2e stray payment past the block scan",
        )
        invoice_id = str(invoice["id"])
        stray_wei = 20 * self.network.native_unit_wei
        await asyncio.sleep(3)  # the watcher reads the new deposit once before it stops
        await self.watcher.stop()
        try:
            transaction_hash = await self.chain.send_transaction(
                sender=payer, to=str(invoice["deposit_address"]), value_wei=stray_wei
            )
            await self.chain.wait_for_receipt(transaction_hash)
            await self.chain.call("anvil_mine", hex(self.network.native_attribution_window_blocks + 100))
        finally:
            await self.watcher.start()
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="a final stray row",
            condition=self.are_stray_payments_final,
        )
        stray_rows = self.documents.read_objects(invoice, "stray_payments")
        self.checks.require(
            len(stray_rows) == 1
            and stray_rows[0]["from_address"] is None
            and stray_rows[0]["refund_handling"] == "owner_settles",
            message=f"stray rows {stray_rows}, expected one with no sender for the owner",
        )
        await self.database.wait_for_account_events(invoice_id, expected_types={"invoice.stray_payment"})
        await asyncio.sleep(5)  # a few more ticks: nothing goes to an unknown sender
        self.checks.require(
            await self.records.count_operations(invoice_id, kind="refund") == 0,
            message="a refund for money with no sender",
        )
        # Read before the command: the refund it queues can be final by the time it returns.
        payer_balance = await self.chain.read_native_balance(payer)
        exit_code, output = await self.compose.run_operator_cli(
            "record-stray-payment-from-transaction", transaction_hash, "--chain", self.network.chain_key
        )
        self.checks.require(
            exit_code == 0, message=f"record-stray-payment-from-transaction exited {exit_code}: {output[-500:]}"
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final stray refund", condition=self.api.is_last_refund_final
        )
        await asyncio.sleep(5)  # a few more ticks: no second refund
        stray_rows = self.documents.read_objects(await self.api.read_invoice(invoice_id), "stray_payments")
        self.checks.require(
            len(stray_rows) == 1
            and stray_rows[0]["from_address"] == payer
            and stray_rows[0]["transaction_hash"] == transaction_hash
            and stray_rows[0]["refund_handling"] == "automatic",
            message=f"stray rows {stray_rows}, expected only the attributed one",
        )
        refunded_wei = await self.chain.read_native_balance(payer) - payer_balance
        self.checks.require(
            refunded_wei == stray_wei, message=f"payer got {refunded_wei} wei back, expected {stray_wei}"
        )
        self.checks.require(
            await self.records.count_operations(invoice_id, kind="refund") == 1, message="not exactly one refund"
        )
        return {"invoice_id": invoice_id, "transaction_hash": transaction_hash, "stray_rows": stray_rows,
                "refunds": invoice["refunds"], "refunded_wei": refunded_wei}  # fmt: skip

    async def scenario_payment_credited_before_its_sender_is_found(self) -> dict[str, object]:
        """A native payment made while the watcher was down, under more blocks than one tick reads: the invoice is credited
        first, later ticks find the sender, and the overpaid part then goes back to them once."""
        payer = self.late_found_payer.address
        invoice = await self.api.create_invoice(
            amount="1",
            currency="USD",
            asset_symbols=[self.network.native_symbol],
            destination_address=self.stack.operator_destination_address,
            note="e2e sender found after the credit",
        )
        invoice_id = str(invoice["id"])
        # The fork's block times trail the wall clock: start the quote earlier so it values the payment.
        await self.database.run_sql(
            f"UPDATE price_quotes SET created_at = now() - interval '10 minutes' WHERE invoice_id = '{invoice_id}'",  # noqa: S608
        )
        paid_wei = self.chain.to_base_units(str(invoice["amount_due"]), decimals=18) + 20 * self.network.native_unit_wei
        await asyncio.sleep(3)  # the watcher reads the new deposit once before it stops
        await self.watcher.stop()
        try:
            transaction_hash = await self.chain.send_transaction(
                sender=payer, to=str(invoice["deposit_address"]), value_wei=paid_wei
            )
            await self.chain.wait_for_receipt(transaction_hash)
            payer_balance = await self.chain.read_native_balance(payer)
            # Inside the blocks the watcher looks back over, but more than the 50 one tick reads.
            await self.chain.call("anvil_mine", hex(self.network.native_attribution_window_blocks - 50))
        finally:
            await self.watcher.start()
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final overpay refund", condition=self.api.is_last_refund_final
        )
        await asyncio.sleep(5)  # a few more ticks: no second refund
        invoice = await self.api.read_invoice(invoice_id)
        self.checks.require(invoice["status"] == "overpaid", message=f"status {invoice['status']}, expected overpaid")
        payments = self.documents.read_objects(invoice, "payments")
        self.checks.require(
            len(payments) == 1
            and payments[0]["from_address"] == payer
            and payments[0]["transaction_hash"] == transaction_hash,
            message=f"payments {payments}, expected the one the payer sent",
        )
        refunded_wei = await self.chain.read_native_balance(payer) - payer_balance
        refund_wei = self.chain.to_base_units(
            str(self.documents.read_value(invoice, "refunds", 0, "amount")), decimals=18
        )
        self.checks.require(
            refunded_wei == refund_wei
            and 19 * self.network.native_unit_wei < refund_wei < 21 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, the refund says {refund_wei}",
        )
        self.checks.require(
            await self.records.count_operations(invoice_id, kind="refund") == 1, message="not exactly one refund"
        )
        return {"invoice_id": invoice_id, "transaction_hash": transaction_hash, "refunded_wei": refunded_wei}
