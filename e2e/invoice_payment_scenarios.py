"""Fork e2e scenarios of ``polygon_fork_flow.py``: what a payment makes of an invoice, and payments between ``latest``
and ``finalized``."""

import asyncio
from datetime import UTC, datetime

from eth_abi import encode
from eth_account import Account
from eth_utils import keccak
from fork_stack import ForkStack
from json_documents import JSONDocuments


class InvoicePaymentScenarios:
    """Invoices paid exactly, in parts, too much, too late and swept by a stranger; payments a reorg drops or moves, and
    those that are final only after a quote or a deadline passed."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.database = stack.database
        self.documents = JSONDocuments()
        self.usdc_payer = stack.accounts.create()
        self.eur_payer = stack.accounts.create()
        self.overpaying_payer = stack.accounts.create()
        self.late_payer = stack.accounts.create()
        self.third_party_sweep_payer = stack.accounts.create()
        self.third_party = stack.accounts.create()
        self.three_inputs_payer = stack.accounts.create()
        self.partial_payer = stack.accounts.create()
        self.reorged_payer = stack.accounts.create()
        self.quote_payer = stack.accounts.create()
        self.reorged_token_payer = stack.accounts.create()
        self.other_token_sender = stack.accounts.create()
        self.top_up_payer = stack.accounts.create()

    async def scenario_usdc_paid_exactly(self) -> dict[str, object]:
        """A 10 USD USDC invoice paid exactly."""
        destination = Account.create().address
        payer = self.usdc_payer.address
        invoice = await self.api.create_invoice(
            amount="10", currency="USD", asset_symbols=["USDC"], destination_address=destination, note="e2e usdc"
        )
        invoice_id = str(invoice["id"])
        amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        await self.chain.fund_with_usdc(payer, base_units=100 * self.network.usdc_base_units)
        await self.chain.pay_usdc(str(invoice["deposit_address"]), sender=payer, base_units=amount_base_units)
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        destination_balance = await self.chain.read_usdc_balance(destination)
        self.checks.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
        self.checks.require(
            destination_balance == amount_base_units,
            message=f"destination holds {destination_balance}, expected {amount_base_units}",
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.paid", "invoice.swept"}
        )
        return {"invoice_id": invoice_id, "amount_due": invoice["amount_due"], "price": invoice["price"],
                "destination_usdc_base_units": destination_balance, "account_events": account_event_types}  # fmt: skip

    async def scenario_eur_underpaid_then_topped_up(self) -> dict[str, object]:
        """A native-coin invoice priced in EUR, underpaid, then topped up."""
        destination = Account.create().address
        payer = self.eur_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency="EUR",
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e eur",
        )
        invoice_id = str(invoice["id"])
        amount_due_wei = self.chain.to_base_units(str(invoice["amount_due"]), decimals=18)
        first_payment_wei = amount_due_wei // 2
        await self.chain.pay_native(str(invoice["deposit_address"]), sender=payer, value_wei=first_payment_wei)
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
        )
        remaining_wei = self.chain.to_base_units(str(invoice["amount_remaining"]), decimals=18)
        await self.chain.pay_native(str(invoice["deposit_address"]), sender=payer, value_wei=remaining_wei)
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        destination_balance = await self.chain.read_native_balance(destination)
        self.checks.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
        self.checks.require(
            destination_balance == first_payment_wei + remaining_wei,
            message=f"destination holds {destination_balance} wei",
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.underpaid", "invoice.paid", "invoice.swept"}
        )
        return {
            "invoice_id": invoice_id,
            "amount_due": invoice["amount_due"],
            "price": invoice["price"],
            "payments_wei": [first_payment_wei, remaining_wei],
            "destination_wei": destination_balance,
            "account_events": account_event_types,
        }

    async def scenario_overpaid_then_refunded(self) -> dict[str, object]:
        """Overpaid: once final, the excess goes back to its sender by itself, and the whole deposit goes to the
        destination (the operator's own: the only one refunds are for)."""
        destination = self.stack.operator_destination_address
        destination_balance_before = await self.chain.read_native_balance(destination)
        payer = self.overpaying_payer.address
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e overpaid",
        )
        invoice_id = str(invoice["id"])
        paid_wei = 40 * self.network.native_unit_wei
        await self.chain.pay_native(str(invoice["deposit_address"]), sender=payer, value_wei=paid_wei)
        payer_balance_before_refund = await self.chain.read_native_balance(payer)
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="final sweep and refund",
            condition=lambda current: self.api.is_last_sweep_final(current) and self.api.is_last_refund_final(current),
        )
        self.checks.require(invoice["status"] == "overpaid", message=f"status {invoice['status']}, expected overpaid")
        refunded_wei = await self.chain.read_native_balance(payer) - payer_balance_before_refund
        expected_refund_wei = paid_wei - 2 * self.network.native_unit_wei
        destination_balance = await self.chain.read_native_balance(destination) - destination_balance_before
        self.checks.require(
            refunded_wei == expected_refund_wei,
            message=f"payer got {refunded_wei} wei back, expected {expected_refund_wei}",
        )
        self.checks.require(
            destination_balance == paid_wei, message=f"destination got {destination_balance} wei, expected {paid_wei}"
        )
        self.checks.require(
            len(self.documents.read_list(invoice, "refunds")) == 1, message=f"refunds {invoice['refunds']}"
        )
        self.checks.require(
            self.documents.read_value(invoice, "refund_offer", "unavailable_reason") == "already_refunded",
            message=f"refund offer {invoice['refund_offer']}",
        )
        second_offer_reply = await self.http_client.post(f"{self.api.url}/public/invoices/{invoice_id}/refund-offers")
        self.checks.require(
            second_offer_reply.status_code >= 400,
            message=f"a refund-offers call after the refund got {second_offer_reply.status_code}",
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.overpaid", "invoice.swept", "invoice.refunded"}
        )
        return {"invoice_id": invoice_id, "refunded_wei": refunded_wei, "destination_wei": destination_balance,
                "refunds": invoice["refunds"], "account_events": account_event_types}  # fmt: skip

    async def scenario_expired_then_paid_late(self) -> dict[str, object]:
        """An invoice left to expire, paid late, swept by the rescan."""
        destination = Account.create().address
        payer = self.late_payer.address
        invoice = await self.api.create_invoice(
            amount="1",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e late",
            lifetime_seconds=300,
        )
        invoice_id = str(invoice["id"])
        # Five minutes is the shortest lifetime; move the deadline instead of waiting it out.
        await self.database.run_sql(
            f"update invoices set expires_at = now() - interval '1 day' where id = '{invoice_id}'"  # noqa: S608
        )
        await self.api.wait_for_invoice(
            invoice_id, description="expired", condition=lambda current: current["status"] == "expired"
        )
        paid_wei = self.network.native_unit_wei
        await self.chain.pay_native(str(invoice["deposit_address"]), sender=payer, value_wei=paid_wei)
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="late payment swept",
            condition=lambda current: bool(current["has_late_payment"]) and self.api.is_last_sweep_final(current),
        )
        destination_balance = await self.chain.read_native_balance(destination)
        self.checks.require(
            destination_balance == paid_wei, message=f"destination holds {destination_balance} wei, expected {paid_wei}"
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.expired", "invoice.late_payment", "invoice.swept"}
        )
        return {"invoice_id": invoice_id, "status": invoice["status"], "has_late_payment": invoice["has_late_payment"],
                "destination_wei": destination_balance, "account_events": account_event_types}  # fmt: skip

    async def scenario_third_party_sweep(self) -> dict[str, object]:
        """A third party sweeps a deposit before the watcher does."""
        destination = Account.create().address
        payer = self.third_party_sweep_payer.address
        third_party = self.third_party.address
        invoice = await self.api.create_invoice(
            amount="1",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e third party",
        )
        invoice_id = str(invoice["id"])
        sweep_data = await self.build_sweep_data(invoice_id, destination=destination)
        paid_wei = self.network.native_unit_wei
        # Payment and sweep land in one block, before the watcher can see the payment final.
        await self.chain.call("evm_setIntervalMining", 0)
        try:
            payment_hash = await self.chain.send_transaction(
                sender=payer, to=str(invoice["deposit_address"]), value_wei=paid_wei, gas=50_000
            )
            sweep_hash = await self.chain.send_transaction(
                sender=third_party,
                to=self.stack.factory_addresses[self.network.chain_key],
                data=sweep_data,
                gas=400_000,
            )
            await self.chain.call("evm_mine")
        finally:
            await self.chain.call("evm_setIntervalMining", 1)
        await self.chain.wait_for_receipt(payment_hash)
        await self.chain.wait_for_receipt(sweep_hash)
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="paid", condition=lambda current: current["status"] == "paid"
        )
        # Give the watcher a few ticks to (not) sweep an empty deposit.
        await asyncio.sleep(8)
        invoice = await self.api.read_invoice(invoice_id)
        destination_balance = await self.chain.read_native_balance(destination)
        self.checks.require(
            destination_balance == paid_wei, message=f"destination holds {destination_balance} wei, expected {paid_wei}"
        )
        self.checks.require(
            invoice["amount_received"] == "1", message=f"amount_received {invoice['amount_received']}, expected 1"
        )
        # The sweep hid the rise at `latest`; the payment is still attributed once final.
        payment_hashes = [payment["transaction_hash"] for payment in self.documents.read_objects(invoice, "payments")]
        self.checks.require(
            payment_hashes == [payment_hash], message=f"payments {invoice['payments']}, expected {payment_hash}"
        )
        account_event_types = await self.database.wait_for_account_events(invoice_id, expected_types={"invoice.paid"})
        return {"invoice_id": invoice_id, "status": invoice["status"], "sweeps": invoice["sweeps"],
                "destination_wei": destination_balance, "account_events": account_event_types}  # fmt: skip

    async def scenario_three_inputs_then_the_rest_refunded(self) -> dict[str, object]:
        """One address pays in three parts until past the amount: underpaid, underpaid, overpaid. The excess of the last
        input goes back by itself once final and the destination gets everything paid."""
        payer = self.three_inputs_payer
        destination = self.stack.operator_destination_address
        destination_balance_before = await self.chain.read_native_balance(destination)
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e three inputs then the rest refunded",
        )
        invoice_id = str(invoice["id"])
        deposit = str(invoice["deposit_address"])
        statuses: list[str] = []
        for input_wei, expected_status in [
            (self.network.native_unit_wei, "underpaid"),
            (self.network.native_unit_wei // 2, "underpaid"),
            (self.network.native_unit_wei // 2 + 20 * self.network.native_unit_wei, "overpaid"),
        ]:
            await self.chain.pay_native(deposit, sender=payer.address, value_wei=input_wei)
            payer_balance_after_input = await self.chain.read_native_balance(payer.address)
            invoice = await self.api.wait_for_invoice(
                invoice_id,
                description=expected_status,
                condition=lambda current, wanted=expected_status: current["status"] == wanted,
            )
            statuses.append(str(invoice["status"]))
        self.checks.require(
            len(self.documents.read_list(invoice, "payments")) == 3, message=f"payments {invoice['payments']}"
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="final sweep and refund",
            condition=lambda current: self.api.is_last_sweep_final(current) and self.api.is_last_refund_final(current),
        )
        refunded_wei = await self.chain.read_native_balance(payer.address) - payer_balance_after_input
        self.checks.require(
            refunded_wei == 20 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, expected 20 {self.network.native_symbol}",
        )
        self.checks.require(
            len(self.documents.read_list(invoice, "refunds")) == 1
            and self.documents.read_value(invoice, "refunds", 0, "amount") == "20",
            message=f"refunds {invoice['refunds']}",
        )
        destination_balance = await self.chain.read_native_balance(destination) - destination_balance_before
        self.checks.require(
            destination_balance == 22 * self.network.native_unit_wei,
            message=f"destination got {destination_balance} wei, expected 22 {self.network.native_symbol}",
        )
        return {"invoice_id": invoice_id, "statuses": statuses, "refunds": invoice["refunds"], "refunded_wei": refunded_wei,
                "destination_wei": destination_balance}  # fmt: skip

    async def build_sweep_data(self, invoice_id: str, *, destination: str) -> str:
        """The factory call that sweeps the invoice's deposit, which anyone may send."""
        invoice_salt = bytes.fromhex(
            await self.database.run_sql(f"select encode(invoice_salt, 'hex') from invoices where id = '{invoice_id}'")
        )
        sweep_data = "0x" + keccak(text="sweepToDestination(bytes32,address,address[])")[:4].hex()
        sweep_data += encode(["bytes32", "address", "address[]"], [invoice_salt, destination, []]).hex()
        return sweep_data

    async def scenario_accept_partial_after_a_third_party_sweep(self) -> dict[str, object]:
        """Underpaid, then a third party sweeps the deposit (anyone may run the factory's sweep): accept-partial-payment
        must not pay for a sweep of an empty deposit, and the invoice closes as paid (seen live)."""
        payer = self.partial_payer
        destination = Account.create().address
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e accept-partial after a third-party sweep",
        )
        invoice_id = str(invoice["id"])
        await self.chain.pay_native(
            str(invoice["deposit_address"]), sender=payer.address, value_wei=self.network.native_unit_wei
        )
        await self.api.wait_for_invoice(
            invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
        )
        sweep_data = await self.build_sweep_data(invoice_id, destination=destination)
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer.address,
                to=self.stack.factory_addresses[self.network.chain_key],
                data=sweep_data,
                gas=400_000,
            ),
        )
        await asyncio.sleep(6)  # a few ticks: the watcher reads the emptied deposit
        reply = await self.http_client.post(
            f"{self.api.url}/invoices/{invoice_id}/accept-partial-payment", headers=self.api.account_headers
        )
        self.checks.require(
            reply.status_code == 200, message=f"accept-partial-payment: {reply.status_code} {reply.text}"
        )
        await asyncio.sleep(6)
        operations = int(
            await self.database.run_sql(f"SELECT count(*) FROM outgoing_operations WHERE invoice_id = '{invoice_id}'")
        )
        self.checks.require(operations == 0, message=f"{operations} operations for an empty deposit")
        closed = await self.database.run_sql(f"SELECT closed_at IS NOT NULL FROM invoices WHERE id = '{invoice_id}'")
        invoice = await self.api.read_invoice(invoice_id)
        self.checks.require(
            invoice["status"] == "paid" and closed == "t", message=f"status {invoice['status']}, closed {closed}"
        )
        self.checks.require(
            await self.chain.read_native_balance(destination) == self.network.native_unit_wei,
            message=f"the destination lacks the 1 {self.network.native_symbol}",
        )
        return {"invoice_id": invoice_id, "status": invoice["status"], "operations": operations}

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
        feed at the finalized head's time. The fork's feeds never move, so the quote's POL price is doubled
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
                    raise AssertionError(f"no block {receipt['blockNumber']}")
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
        await self.chain.pay_native(deposit_address, sender=payer, value_wei=self.network.native_unit_wei)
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
        once."""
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
