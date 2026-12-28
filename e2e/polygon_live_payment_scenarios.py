"""POL payments a wallet, an exchange or an attacker can make, on live Polygon."""

import asyncio
from decimal import Decimal
import time
from unittest import SkipTest

from eth_abi import encode
from eth_account.signers.local import LocalAccount
from eth_utils import function_signature_to_4byte_selector
from polygon_live_chain import GWEI, NATIVE_TRANSFER_GAS
from polygon_live_gateway import API_URL
from polygon_live_run import PolygonLiveRun

# A deposit with its forwarder clone runs code on receipt (~23,700 gas); room to spare, no estimate from a lagging node.
DEPLOYED_DEPOSIT_TRANSFER_GAS = 50_000
MULTICALL3_ADDRESS = "0xcA11bde05977b3631167028862bE2a173976CA11"
AGGREGATE3_VALUE_SELECTOR = function_signature_to_4byte_selector("aggregate3Value((address,bool,uint256,bytes)[])")
FACTORY_ADDRESS = "0x91749BD4e0Db4050D4F0B07f0E8f929Da552a661"
SWEEP_TO_DESTINATION_SELECTOR = function_signature_to_4byte_selector("sweepToDestination(bytes32,address,address[])")
RESCAN_WAIT_SECONDS = 720
# kill_watcher_mid_sweep.sh finds the invoice by it.
WATCHER_CRASH_NOTE = "live e2e: watcher killed mid-sweep"


class PolygonLivePaymentScenarios:
    """Invoices in POL whose money ends at the operator: what is credited, attributed and swept."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.checks = live.checks
        self.chain = live.chain
        self.gateway = live.gateway
        self.database = live.database
        self.http_client = live.http_client
        self.operator = live.accounts.operator
        self.payer = live.accounts.payer
        self.second_payer = live.accounts.second_payer

    async def scenario_speed_up(self) -> dict[str, object]:
        """A payment held back under the base fee, then the same payment at its nonce with real fees (a new TXID)."""
        amount_wei = self.chain.to_wei("0.6")
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: speed-up")
        deposit_address = invoice["deposit_address"]
        nonce, held_back_hash, held_back_answers = await self.send_held_back(
            self.payer, to=deposit_address, value_wei=amount_wei
        )
        await asyncio.sleep(20)
        held_view = await self.gateway.read_invoice(invoice["id"])
        self.checks.require(
            held_view["status"] == "awaiting_payment",
            message=f"status {held_view['status']} while the payment was held back",
        )
        self.checks.require(
            await self.chain.read_receipt(held_back_hash) is None, message="the held-back payment mined"
        )
        replacement_hash = await self.chain.send_native(
            self.payer, to=deposit_address, value_wei=amount_wei, nonce=nonce
        )
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        payment_hashes = [payment["transaction_hash"] for payment in invoice["payments"]]
        self.checks.require(
            payment_hashes == [replacement_hash],
            message=f"payments {payment_hashes}, expected only {replacement_hash}",
        )
        self.checks.require(invoice["amount_received"] == "0.6", message=f"received {invoice['amount_received']}")
        self.checks.require(
            await self.chain.read_receipt(held_back_hash) is None, message="the replaced payment has a receipt"
        )
        return {"invoice": invoice["id"], "abandoned": held_back_hash, "abandoned_broadcast": held_back_answers,
                "replacement": replacement_hash}  # fmt: skip

    async def scenario_cancel_then_pay(self) -> dict[str, object]:
        """A payment held back, cancelled by a self-transfer at its nonce; nothing is credited; then a real payment."""
        amount_wei = self.chain.to_wei("0.6")
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: cancel then pay")
        deposit_address = invoice["deposit_address"]
        nonce, held_back_hash, held_back_answers = await self.send_held_back(
            self.payer, to=deposit_address, value_wei=amount_wei
        )
        await asyncio.sleep(10)
        cancel_hash = await self.chain.send_native(self.payer, to=self.payer.address, value_wei=0, nonce=nonce)
        await asyncio.sleep(15)
        cancelled_view = await self.gateway.read_invoice(invoice["id"])
        self.checks.require(
            cancelled_view["status"] == "awaiting_payment" and not cancelled_view["payments"],
            message=f"after the cancel: {cancelled_view['status']}, payments {cancelled_view['payments']}",
        )
        self.checks.require(
            await self.chain.read_native_balance(deposit_address) == 0,
            message="the deposit holds money after the cancel",
        )
        payment_hash = await self.chain.send_native(self.payer, to=deposit_address, value_wei=amount_wei)
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        self.checks.require(
            [payment["transaction_hash"] for payment in invoice["payments"]] == [payment_hash],
            message=f"payments {invoice['payments']}",
        )
        return {"invoice": invoice["id"], "abandoned": held_back_hash, "abandoned_broadcast": held_back_answers,
                "cancel": cancel_hash, "payment": payment_hash}  # fmt: skip

    async def send_held_back(
        self, account: LocalAccount, *, to: str, value_wei: int
    ) -> tuple[int, str, dict[str, str]]:
        """A valid payment whose fee cap sits under the base fee, so it waits in the pools unmined: what a payer's
        wallet leaves behind before a speed-up or a cancel. (nonce, hash, what each RPC answered)."""
        base_fee, _, _ = await self.chain.read_fees()
        maximum_fee = min(50 * GWEI, max(26 * GWEI, base_fee // 3))
        if maximum_fee >= base_fee:
            raise SkipTest(f"base fee {base_fee / GWEI:.0f} gwei is too low to hold a transaction back")
        nonce = await self.chain.read_pending_nonce(account.address)
        raw_transaction, transaction_hash = self.chain.sign_transaction(
            account, nonce=nonce, to=to, value_wei=value_wei, maximum_fee=maximum_fee, tip=25 * GWEI,
            gas=NATIVE_TRANSFER_GAS,
        )  # fmt: skip
        return nonce, transaction_hash, await self.chain.broadcast_to_every_rpc(raw_transaction)

    async def scenario_late_payment_swept(self) -> dict[str, object]:
        """Money sent to a deposit after its invoice was paid and swept: flagged and swept by the rescan."""
        amount_wei = self.chain.to_wei("0.6")
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: late payment")
        await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=amount_wei)
        await self.gateway.wait_until_paid_and_swept(invoice["id"])
        late_hash = await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=amount_wei)
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="late payment swept", timeout_seconds=RESCAN_WAIT_SECONDS,
            condition=lambda current: current["has_late_payment"] and len(current["sweeps"]) >= 2
            and self.gateway.is_swept_final(current),
        )  # fmt: skip
        return {"invoice": invoice["id"], "late_payment": late_hash, "sweeps": invoice["sweeps"]}

    async def scenario_dust_on_a_closed_deposit_is_not_swept(self) -> dict[str, object]:
        """1 wei to a paid and swept deposit must not make the operator pay a sweep's gas (dust griefing)."""
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: dust after the sweep")
        await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=self.chain.to_wei("0.6"))
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        dust_hash = await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=1)
        started = time.monotonic()
        while time.monotonic() - started < RESCAN_WAIT_SECONDS:
            current = await self.gateway.read_invoice(invoice["id"])
            self.checks.require(len(current["sweeps"]) == 1, message=f"the dust was swept: {current['sweeps']}")
            await asyncio.sleep(10)
        return {"invoice": invoice["id"], "dust": dust_hash, "watched_seconds": RESCAN_WAIT_SECONDS}

    async def scenario_two_senders_split_one_invoice(self) -> dict[str, object]:
        """Two accounts pay half each: one invoice, two attributed payments, paid once, swept once."""
        half_wei = self.chain.to_wei("0.3")
        await self.chain.send_native(self.payer, to=self.second_payer.address, value_wei=self.chain.to_wei("0.35"))
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: two senders")
        first_hash = await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=half_wei)
        invoice = await self.wait_until_underpaid(invoice["id"])
        self.checks.require(invoice["amount_remaining"] == "0.3", message=f"remaining {invoice['amount_remaining']}")
        second_hash = await self.chain.send_native(self.second_payer, to=invoice["deposit_address"], value_wei=half_wei)
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        senders = {payment["transaction_hash"]: payment["from_address"] for payment in invoice["payments"]}
        self.checks.require(
            senders == {first_hash: self.payer.address, second_hash: self.second_payer.address},
            message=f"payments {invoice['payments']}",
        )
        self.checks.require(len(invoice["sweeps"]) == 1, message=f"sweeps {invoice['sweeps']}")
        return {"invoice": invoice["id"], "payments": invoice["payments"]}

    async def scenario_one_contract_call_pays_two_invoices(self) -> dict[str, object]:
        """Multicall3's aggregate3Value pays two deposits in one transaction (internal transfers, as an exchange batch
        or a smart wallet sends): both invoices are credited and swept, and no sender is invented for them."""
        amount_wei = self.chain.to_wei("0.6")
        first = await self.gateway.create_pol_invoice("0.6", note="live e2e: batch payment 1")
        second = await self.gateway.create_pol_invoice("0.6", note="live e2e: batch payment 2")
        calls = [
            (first["deposit_address"], False, amount_wei, b""),
            (second["deposit_address"], False, amount_wei, b""),
        ]
        batch_hash = await self.chain.send_contract_call(
            self.payer, to=MULTICALL3_ADDRESS, value_wei=self.chain.to_wei("1.2"),
            call_data=AGGREGATE3_VALUE_SELECTOR + encode(["(address,bool,uint256,bytes)[]"], [calls]),
        )  # fmt: skip
        first = await self.gateway.wait_until_paid_and_swept(first["id"])
        second = await self.gateway.wait_until_paid_and_swept(second["id"])
        for invoice in (first, second):
            # No row: money no direct transaction explains is the unknown sender's share (accounting_service.py).
            self.checks.require(
                invoice["amount_received"] == "0.6" and invoice["payments"] == [],
                message=f"{invoice['id']} received {invoice['amount_received']}, payments {invoice['payments']}",
            )
        return {"invoices": [first["id"], second["id"]], "batch_transaction": batch_hash,
                "payments": [first["payments"], second["payments"]]}  # fmt: skip

    async def scenario_accuracy_boundary_then_accept_partial(self) -> dict[str, object]:
        """1% accuracy: 0.594 of 0.6 POL (a wallet or exchange keeping a fee) is paid; 0.5939 is underpaid, then the
        account accepts it as partial and it sweeps."""
        inside = await self.gateway.create_pol_invoice(
            "0.6", note="live e2e: inside the accuracy buffer", underpayment_tolerance_percent="1"
        )
        outside = await self.gateway.create_pol_invoice(
            "0.6", note="live e2e: outside the accuracy buffer", underpayment_tolerance_percent="1"
        )
        await self.chain.send_native(self.payer, to=inside["deposit_address"], value_wei=self.chain.to_wei("0.594"))
        await self.chain.send_native(self.payer, to=outside["deposit_address"], value_wei=self.chain.to_wei("0.5939"))
        inside = await self.gateway.wait_until_paid_and_swept(inside["id"])
        outside = await self.wait_until_underpaid(outside["id"])
        self.checks.require(
            not inside["is_partial_payment_accepted"], message="a payment inside the buffer is flagged partial"
        )
        self.checks.require(not outside["sweeps"], message=f"an underpaid deposit was swept: {outside['sweeps']}")
        accept_url = f"{API_URL}/invoices/{outside['id']}/accept-partial-payment"
        reply = await self.http_client.post(accept_url, headers=self.gateway.account_headers)
        self.checks.require(
            reply.status_code == 200, message=f"accept-partial-payment: {reply.status_code} {reply.text}"
        )
        outside = await self.gateway.wait_for_invoice(
            outside["id"], description="partial paid and swept", condition=self.gateway.is_paid_and_swept
        )
        self.checks.require(
            outside["is_partial_payment_accepted"] and outside["amount_received"] == "0.5939",
            message=f"partial {outside['is_partial_payment_accepted']}",
        )
        second_accept = await self.http_client.post(accept_url, headers=self.gateway.account_headers)
        self.checks.require(
            second_accept.status_code == 400, message=f"a second accept-partial-payment got {second_accept.status_code}"
        )
        return {"inside": inside["id"], "outside": outside["id"], "outside_sweeps": outside["sweeps"]}

    async def scenario_cancel_while_a_payment_is_in_flight(self) -> dict[str, object]:
        """The account cancels while a payment is on its way: either the cancel is refused (the watcher saw it) and the
        invoice is paid, or the cancel wins and the late money is swept and flagged by the rescan. Never lost."""
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: cancel while paying")
        _, maximum_fee, tip = await self.chain.read_fees()
        raw_transaction, payment_hash = self.chain.sign_transaction(
            self.payer, nonce=await self.chain.read_pending_nonce(self.payer.address), to=invoice["deposit_address"],
            value_wei=self.chain.to_wei("0.6"), maximum_fee=maximum_fee, tip=tip, gas=NATIVE_TRANSFER_GAS,
        )  # fmt: skip
        await self.chain.broadcast_to_every_rpc(raw_transaction)
        cancel_reply = await self.http_client.post(
            f"{API_URL}/invoices/{invoice['id']}/cancel", headers=self.gateway.account_headers
        )
        await self.chain.wait_for_receipt(payment_hash)
        if cancel_reply.status_code == 400:
            invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
            return {"invoice": invoice["id"], "cancel": "refused", "status": invoice["status"]}
        self.checks.require(
            cancel_reply.status_code == 200, message=f"cancel: {cancel_reply.status_code} {cancel_reply.text}"
        )
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="late money swept", timeout_seconds=RESCAN_WAIT_SECONDS,
            condition=lambda current: current["has_late_payment"] and self.gateway.is_swept_final(current),
        )  # fmt: skip
        self.checks.require(invoice["status"] == "cancelled", message=f"status {invoice['status']}")
        return {"invoice": invoice["id"], "cancel": "won", "sweeps": invoice["sweeps"]}

    async def scenario_payment_with_too_little_gas_is_not_credited(self) -> dict[str, object]:
        """A deposit someone already deployed (anyone may run the factory's sweep) runs code on receipt, so a wallet's
        21,000-gas payment reverts. Sent right before a real top-up, it is neither credited nor recorded as a payment
        (it would have claimed a refund share); the top-up pays the invoice."""
        half_wei = self.chain.to_wei("0.3")
        invoice = await self.gateway.create_pol_invoice("0.6", note="live e2e: a payment with too little gas")
        deposit = invoice["deposit_address"]
        first_hash = await self.chain.send_native(self.payer, to=deposit, value_wei=half_wei)
        invoice = await self.wait_until_underpaid(invoice["id"])
        third_party_sweep_hash = await self.sweep_as_a_third_party(invoice["id"], deposit=deposit)
        _, maximum_fee, tip = await self.chain.read_fees()
        # From the sweep call itself, not a pending read: a load-balanced endpoint's lagging node handed back a used
        # nonce and estimated 21,000 for a deposit whose clone it had not seen yet (2026-10-09).
        nonce = await self.read_transaction_nonce(third_party_sweep_hash) + 1
        reverting_raw, reverting_hash = self.chain.sign_transaction(
            self.payer, nonce=nonce, to=deposit, value_wei=self.chain.to_wei("0.5"), maximum_fee=maximum_fee, tip=tip,
            gas=NATIVE_TRANSFER_GAS,
        )  # fmt: skip
        top_up_raw, top_up_hash = self.chain.sign_transaction(
            self.payer, nonce=nonce + 1, to=deposit, value_wei=half_wei, maximum_fee=maximum_fee, tip=tip,
            gas=DEPLOYED_DEPOSIT_TRANSFER_GAS,
        )  # fmt: skip
        await self.chain.broadcast_to_every_rpc(reverting_raw)
        await self.chain.broadcast_to_every_rpc(top_up_raw)
        deadline = time.monotonic() + 180
        while (reverting_receipt := await self.chain.read_receipt(reverting_hash)) is None:
            self.checks.require(time.monotonic() < deadline, message="the 21,000-gas payment was not mined in 180 s")
            await asyncio.sleep(2)
        self.checks.require(
            reverting_receipt["status"] == "0x0",
            message="the 21,000-gas payment to a deployed deposit did not revert",
        )
        await self.chain.wait_for_receipt(top_up_hash)
        # All 0.6 swept: the third party's 0.3, then the gateway's own sweep of the 0.3 top-up (under the dust floor, but
        # the gateway had not swept this deposit itself yet; 2026-10-09).
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="paid and all of it swept",
            condition=lambda current: self.gateway.is_paid_and_swept(current)
            and sum(Decimal(sweep["amount"] or "0") for sweep in current["sweeps"]) == Decimal("0.6"),
        )  # fmt: skip
        payment_hashes = [payment["transaction_hash"] for payment in invoice["payments"]]
        self.checks.require(payment_hashes == [first_hash, top_up_hash], message=f"payments {invoice['payments']}")
        self.checks.require(invoice["amount_received"] == "0.6", message=f"received {invoice['amount_received']}")
        top_up_receipt = await self.chain.read_receipt(top_up_hash)
        if top_up_receipt is None:
            raise AssertionError(f"{top_up_hash}: the endpoint no longer shows the top-up's receipt")
        return {"invoice": invoice["id"], "third_party_sweep": third_party_sweep_hash, "reverted": reverting_hash,
                "reverted_block": int(reverting_receipt["blockNumber"], 16), "top_up": top_up_hash,
                "top_up_block": int(top_up_receipt["blockNumber"], 16), "sweeps": invoice["sweeps"]}  # fmt: skip

    async def sweep_as_a_third_party(self, invoice_id: str, *, deposit: str) -> str:
        """The payer runs the factory's sweep itself; returns once the deposit's clone shows."""
        ((invoice_salt,),) = await self.database.fetch_rows(
            "SELECT invoice_salt FROM invoices WHERE id = %s", parameters=(invoice_id,)
        )
        sweep_arguments = encode(["bytes32", "address", "address[]"], [bytes(invoice_salt), self.operator.address, []])
        sweep_hash = await self.chain.send_contract_call(
            self.payer, to=FACTORY_ADDRESS, value_wei=0, call_data=SWEEP_TO_DESTINATION_SELECTOR + sweep_arguments
        )
        deadline = time.monotonic() + 30  # an endpoint's lagging node may not have the sweep's block yet
        while str(await self.chain.call_rpc("eth_getCode", deposit, "latest")) in {"0x", ""}:
            self.checks.require(time.monotonic() < deadline, message="the third-party sweep deployed no clone")
            await asyncio.sleep(2)
        return sweep_hash

    async def read_transaction_nonce(self, transaction_hash: str) -> int:
        match await self.chain.call_rpc("eth_getTransactionByHash", transaction_hash):
            case dict() as transaction:
                return int(str(transaction["nonce"]), 16)
            case answer:
                raise TypeError(f"{transaction_hash}: the endpoint answered {answer!r}, not a transaction")

    async def scenario_sweep_survives_a_watcher_crash(self) -> dict[str, object]:
        """Run beside e2e/kill_watcher_mid_sweep.sh, which SIGKILLs the watcher once this invoice's sweep attempt is
        stored: the restarted watcher finishes that sweep at its nonce, once."""
        invoice = await self.gateway.create_pol_invoice("0.6", note=WATCHER_CRASH_NOTE)
        await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=self.chain.to_wei("0.6"))
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="paid and swept after the crash", condition=self.gateway.is_paid_and_swept,
            timeout_seconds=600,
        )  # fmt: skip
        attempts = await self.database.fetch_rows(
            "SELECT o.nonce, a.transaction_hash, a.receipt_succeeded, a.last_broadcast_at IS NOT NULL FROM outgoing_attempts a "
            "JOIN outgoing_operations o "
            "ON o.id = a.operation_id WHERE o.invoice_id = %s ORDER BY a.id", parameters=(invoice["id"],))  # fmt: skip
        self.checks.require(len(invoice["sweeps"]) == 1, message=f"sweeps {invoice['sweeps']}")
        self.checks.require(
            len({attempt[0] for attempt in attempts}) == 1, message=f"attempts at more than one nonce: {attempts}"
        )
        return {"invoice": invoice["id"], "attempts": [list(attempt) for attempt in attempts]}

    async def wait_until_underpaid(self, invoice_id: str) -> dict:
        return await self.gateway.wait_for_invoice(
            invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
        )
