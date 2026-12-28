"""Fork e2e scenarios of ``polygon_fork_flow.py``: payments between ``latest`` and ``finalized``."""

import asyncio
from datetime import UTC, datetime

from eth_account import Account
from eth_utils import keccak
from fork_stack import ForkStack
from json_documents import JSONDocuments


class PaymentFinalityScenarios:
    """Payments a reorg drops or moves, and those that are final only after a quote or a deadline passed."""

    def __init__(self, stack: ForkStack) -> None:
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.database = stack.database
        self.documents = JSONDocuments()
        self.reorged_payer = stack.accounts.create()
        self.quote_payer = stack.accounts.create()
        self.reorged_token_payer = stack.accounts.create()
        self.other_token_sender = stack.accounts.create()
        self.top_up_payer = stack.accounts.create()

    async def scenario_payment_reorged_out_before_finality(self) -> dict[str, object]:
        """A payment seen at ``latest`` and reorged out before finality is never credited; a new payment is, once."""
        payer = self.reorged_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=Account.create().address,
            note="e2e reorged payment",
        )
        invoice_id = str(invoice["id"])
        deposit_address = str(invoice["deposit_address"])
        await self.chain.pause_mining()
        try:
            abandoned_hash = await self.chain.send_transaction(
                sender=payer, to=deposit_address, value_wei=2 * self.network.native_unit_wei
            )
            # One block: `latest` holds the payment, `finalized` (two behind on the fork) does not.
            await self.chain.call("evm_mine")
            await self.api.wait_for_invoice(
                invoice_id, description="confirming", condition=lambda current: current["status"] == "confirming"
            )
            await self.chain.call("anvil_reorg", 1, [])
            self.checks.require(
                await self.chain.call("eth_getTransactionReceipt", abandoned_hash) is None,
                message="the reorged-out payment still has a receipt",
            )
        finally:
            await self.chain.resume_mining()
        await self.api.wait_for_invoice(
            invoice_id,
            description="awaiting_payment again",
            condition=lambda current: current["status"] == "awaiting_payment",
        )
        # Past the replaced block's finality: still nothing credited, no payment row kept.
        await asyncio.sleep(5)
        invoice = await self.api.read_invoice(invoice_id)
        self.checks.require(
            invoice["status"] == "awaiting_payment"
            and invoice["amount_received"] in {"0", None}
            and not invoice["payments"],
            message=f"after the reorg: {invoice['status']}, received {invoice['amount_received']}, payments {invoice['payments']}",
        )
        payment_hash = await self.chain.send_transaction(
            sender=payer, to=deposit_address, value_wei=2 * self.network.native_unit_wei
        )
        await self.chain.wait_for_receipt(payment_hash)
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        payments = self.documents.read_objects(invoice, "payments")
        self.checks.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
        self.checks.require(
            [payment["transaction_hash"] for payment in payments] == [payment_hash],
            message=f"payments {payments}, expected only {payment_hash}",
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.payment_detected", "invoice.paid", "invoice.swept"}
        )
        self.checks.require(
            account_event_types.count("invoice.paid") == 1, message=f"account events {account_event_types}"
        )
        return {"invoice_id": invoice_id, "abandoned_transaction": abandoned_hash, "payment": payment_hash,
                "account_events": account_event_types}  # fmt: skip

    async def scenario_paid_inside_the_quote_final_after_it(self) -> dict[str, object]:
        """Mined while the quote is live, final after it lapsed: valued at the quote (the payment's block time), not the
        feed at the finalized head's time (2026-10-09). The fork's feeds never move, so the quote's POL price is doubled
        and its amount halved in the database: at the quote that pays the invoice, at the feed it is half short.
        The fork's clock falls behind the real one (69 s seen late in a long run), so the quote is backdated an hour:
        otherwise the payment's block could be older than the quote."""
        payer = self.quote_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency="USD",
            asset_symbols=[self.network.native_symbol],
            destination_address=Account.create().address,
            note="e2e paid inside the quote",
        )
        invoice_id = str(invoice["id"])
        halved_amount_due_wei = -(-self.chain.to_base_units(str(invoice["amount_due"]), decimals=18) // 2)
        await self.database.run_sql(
            f"UPDATE price_quotes SET asset_price_usd = asset_price_usd * 2, amount_base_units = {halved_amount_due_wei}, "
            f"created_at = now() - interval '1 hour' WHERE invoice_id = '{invoice_id}'",
        )
        await self.database.run_sql(
            f"UPDATE invoices SET amount_due_base_units = {halved_amount_due_wei} WHERE id = '{invoice_id}'"
        )
        await self.chain.pause_mining()
        try:
            payment_hash = await self.chain.send_transaction(
                sender=payer, to=str(invoice["deposit_address"]), value_wei=halved_amount_due_wei
            )
            await self.chain.call("evm_mine")
            receipt = await self.chain.wait_for_receipt(payment_hash)
            payment_block = await self.chain.call("eth_getBlockByNumber", receipt["blockNumber"], False)
            match payment_block:
                case {"timestamp": str(block_timestamp)}:
                    payment_block_timestamp = int(block_timestamp, 16)
                case _:
                    payment_block_timestamp = 0
            self.checks.require(payment_block_timestamp > 0, message=f"no block {receipt['blockNumber']}")
            # The quote lapses one second after the payment's block, before that block can be final.
            await self.database.run_sql(
                f"UPDATE price_quotes SET expires_at = to_timestamp({payment_block_timestamp + 1}) "
                f"WHERE invoice_id = '{invoice_id}'",
            )
            await asyncio.sleep(max(0.0, payment_block_timestamp + 2 - datetime.now(UTC).timestamp()))
        finally:
            await self.chain.resume_mining()
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="credited",
            condition=lambda current: current["status"] in {"paid", "underpaid", "overpaid"},
        )
        self.checks.require(
            invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid (credited at the quote)"
        )
        stored_timestamp = await self.database.run_sql(
            f"SELECT block_timestamp FROM invoice_payments WHERE invoice_id = '{invoice_id}'"
        )
        self.checks.require(
            stored_timestamp == str(payment_block_timestamp),
            message=f"payment row block_timestamp {stored_timestamp}, expected {payment_block_timestamp}",
        )
        account_event_types = await self.database.wait_for_account_events(invoice_id, expected_types={"invoice.paid"})
        return {"invoice_id": invoice_id, "status": invoice["status"], "payment_block_timestamp": payment_block_timestamp,
                "paid_wei": halved_amount_due_wei, "account_events": account_event_types}  # fmt: skip

    async def scenario_top_up_final_after_the_deadline(self) -> dict[str, object]:
        """Half paid, then the rest mined a second before ``underpaid_open_until`` and final only after it: the invoice
        stays open while the top-up is not final, then it is paid and swept once, with nothing flagged late."""
        payer = self.top_up_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=Account.create().address,
            note="e2e top-up final after the deadline",
        )
        invoice_id = str(invoice["id"])
        deposit_address = str(invoice["deposit_address"])
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(sender=payer, to=deposit_address, value_wei=self.network.native_unit_wei)
        )
        await self.api.wait_for_invoice(
            invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
        )
        await self.chain.pause_mining()
        try:
            top_up_hash = await self.chain.send_transaction(
                sender=payer, to=deposit_address, value_wei=self.network.native_unit_wei
            )
            await self.chain.call("evm_mine")
            receipt = await self.chain.wait_for_receipt(top_up_hash)
            top_up_block = await self.chain.call("eth_getBlockByNumber", receipt["blockNumber"], False)
            top_up_block_timestamp = int(str(self.documents.read_value(top_up_block, "timestamp")), 16)
            await self.database.run_sql(
                f"UPDATE invoices SET expires_at = to_timestamp({top_up_block_timestamp + 1}), "
                f"underpaid_open_until = to_timestamp({top_up_block_timestamp + 1}) WHERE id = '{invoice_id}'",
            )
            # Several watcher ticks past the deadline by the clock, with the top-up still only at `latest`.
            await asyncio.sleep(max(0.0, top_up_block_timestamp + 1 - datetime.now(UTC).timestamp()) + 6)
            open_state = await self.database.run_sql(
                f"SELECT status || ' ' || (closed_at IS NULL) FROM invoices WHERE id = '{invoice_id}'"
            )
            self.checks.require(
                open_state == "underpaid true", message=f"past the deadline: {open_state}, expected underpaid and open"
            )
        finally:
            await self.chain.resume_mining()
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        self.checks.require(
            invoice["status"] == "paid" and invoice["amount_received"] == "2" and not invoice["has_late_payment"],
            message=f"status {invoice['status']}, received {invoice['amount_received']}, "
            f"late {invoice['has_late_payment']}, expected paid, 2 and nothing late",
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.underpaid", "invoice.paid", "invoice.swept"}
        )
        self.checks.require(
            account_event_types.count("invoice.paid") == 1, message=f"account events {account_event_types}"
        )
        return {"invoice_id": invoice_id, "top_up": top_up_hash, "account_events": account_event_types}

    def find_transfer_log_index(self, receipt: object, *, recipient: str) -> int:
        """The log index of the USDC Transfer to ``recipient`` in a receipt."""
        transfer_topic = "0x" + keccak(text="Transfer(address,address,uint256)").hex()
        recipient_topic = "0x" + "0" * 24 + recipient.lower().removeprefix("0x")
        logs = [] if receipt is None else self.documents.read_objects(receipt, "logs")
        for entry in logs:
            topics = self.documents.read_list(entry, "topics")
            is_usdc_log = str(entry["address"]).lower() == self.network.usdc_address.lower()
            if is_usdc_log and topics[:1] + topics[2:3] == [transfer_topic, recipient_topic]:
                return int(str(entry["logIndex"]), 16)
        raise AssertionError(f"no USDC Transfer to {recipient} in the receipt")

    async def scenario_token_payment_reorged_to_another_log_index(self) -> dict[str, object]:
        """A USDC payment seen at ``latest``, then re-mined by a reorg in the replacing block behind another USDC
        transfer, so its log index changes: it ends as one final row at its canonical block and log index, credited
        once (2026-10-09)."""
        payer = self.reorged_token_payer.address
        other_sender = self.other_token_sender.address
        invoice = await self.api.create_invoice(
            amount="5",
            currency="USDC",
            asset_symbols=["USDC"],
            destination_address=Account.create().address,
            note="e2e token payment reorged to another log index",
        )
        invoice_id = str(invoice["id"])
        deposit_address = str(invoice["deposit_address"])
        amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        await self.chain.fund_with_usdc(payer, base_units=amount_base_units)
        await self.chain.fund_with_usdc(other_sender, base_units=self.network.usdc_base_units)
        await self.chain.pause_mining()
        try:
            payment_raw = await self.chain.sign_local_transaction(
                sender=payer,
                to=self.network.usdc_address,
                data=self.chain.build_erc20_transfer_data(deposit_address, base_units=amount_base_units),
            )
            # Signed now, mined only in the replacing block, ahead of the payment.
            other_raw = await self.chain.sign_local_transaction(
                sender=other_sender,
                to=self.network.usdc_address,
                data=self.chain.build_erc20_transfer_data(
                    Account.create().address, base_units=self.network.usdc_base_units
                ),
            )
            payment_hash = str(await self.chain.call("eth_sendRawTransaction", payment_raw))
            await self.chain.call("evm_mine")
            original_receipt = await self.chain.call("eth_getTransactionReceipt", payment_hash)
            original_log_index = self.find_transfer_log_index(original_receipt, recipient=deposit_address)
            await self.api.wait_for_invoice(
                invoice_id,
                description="confirming with the payment row",
                condition=lambda current: current["status"] == "confirming" and bool(current["payments"]),
            )
            await self.chain.call("anvil_reorg", 1, [[other_raw, 0], [payment_raw, 0]])
        finally:
            await self.chain.resume_mining()
        canonical_receipt = await self.chain.call("eth_getTransactionReceipt", payment_hash)
        self.checks.require(canonical_receipt is not None, message="the replayed payment has no receipt")
        canonical_log_index = self.find_transfer_log_index(canonical_receipt, recipient=deposit_address)
        self.checks.require(
            canonical_log_index != original_log_index,
            message=f"the reorg kept log index {original_log_index}; the scenario did not move the payment",
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        rows = (
            await self.database.run_sql(
                "SELECT log_index || ' ' || block_hash || ' ' || final FROM invoice_payments "
                f"WHERE invoice_id = '{invoice_id}' ORDER BY id",
            )
        ).splitlines()
        canonical_block_hash = self.documents.read_value(canonical_receipt, "blockHash")
        expected_row = f"{canonical_log_index} {canonical_block_hash} true"
        self.checks.require(rows == [expected_row], message=f"payment rows {rows}, expected only [{expected_row}]")
        self.checks.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
        self.checks.require(
            self.chain.to_base_units(str(invoice["amount_received"]), decimals=6) == amount_base_units,
            message=f"received {invoice['amount_received']}, expected {invoice['amount_due']} once",
        )
        return {"invoice_id": invoice_id, "payment": payment_hash, "original_log_index": original_log_index,
                "canonical_log_index": canonical_log_index, "rows": rows}  # fmt: skip
