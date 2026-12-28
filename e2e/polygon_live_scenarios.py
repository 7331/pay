"""The live Polygon scenarios of ``polygon_live_flow.py``."""

import asyncio
from decimal import Decimal
import time
from unittest import SkipTest

from eth_abi import encode
from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import function_signature_to_4byte_selector
from polygon_live_run import API_URL, CHAIN_KEY, GWEI, NATIVE_TRANSFER_GAS, PolygonLiveRun

# A deposit with its forwarder clone runs code on receipt (~23,700 gas); room to spare, no estimate from a lagging node.
DEPLOYED_DEPOSIT_TRANSFER_GAS = 50_000
MULTICALL3_ADDRESS = "0xcA11bde05977b3631167028862bE2a173976CA11"
AGGREGATE3_VALUE_SELECTOR = function_signature_to_4byte_selector("aggregate3Value((address,bool,uint256,bytes)[])")
FACTORY_ADDRESS = "0x91749BD4e0Db4050D4F0B07f0E8f929Da552a661"
SWEEP_TO_DESTINATION_SELECTOR = function_signature_to_4byte_selector("sweepToDestination(bytes32,address,address[])")
RESCAN_WAIT_SECONDS = 720
# kill_watcher_mid_sweep.sh finds the invoice by it.
WATCHER_CRASH_NOTE = "live e2e: watcher killed mid-sweep"
# Five minutes of nonce-taken wait, then every endpoint's receipt check; public endpoints time out.
NEEDS_OWNER_WAIT_SECONDS = 900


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
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: speed-up")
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
        replacement_hash = await self.chain.send(self.payer, to=deposit_address, value_wei=amount_wei, nonce=nonce)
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
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: cancel then pay")
        deposit_address = invoice["deposit_address"]
        nonce, held_back_hash, held_back_answers = await self.send_held_back(
            self.payer, to=deposit_address, value_wei=amount_wei
        )
        await asyncio.sleep(10)
        cancel_hash = await self.chain.send(self.payer, to=self.payer.address, value_wei=0, nonce=nonce)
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
        payment_hash = await self.chain.send(self.payer, to=deposit_address, value_wei=amount_wei)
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
        if (maximum_fee := min(50 * GWEI, max(26 * GWEI, base_fee // 3))) >= base_fee:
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
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: late payment")
        await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=amount_wei)
        await self.gateway.wait_until_paid_and_swept(invoice["id"])
        late_hash = await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=amount_wei)
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="late payment swept", timeout_seconds=RESCAN_WAIT_SECONDS,
            condition=lambda current: current["has_late_payment"] and len(current["sweeps"]) >= 2
            and self.gateway.is_swept_final(current),
        )  # fmt: skip
        return {"invoice": invoice["id"], "late_payment": late_hash, "sweeps": invoice["sweeps"]}

    async def scenario_dust_on_a_closed_deposit_is_not_swept(self) -> dict[str, object]:
        """1 wei to a paid and swept deposit must not make the operator pay a sweep's gas (dust griefing)."""
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: dust after the sweep")
        await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=self.chain.to_wei("0.6"))
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        dust_hash = await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=1)
        started = time.monotonic()
        while time.monotonic() - started < RESCAN_WAIT_SECONDS:
            current = await self.gateway.read_invoice(invoice["id"])
            self.checks.require(len(current["sweeps"]) == 1, message=f"the dust was swept: {current['sweeps']}")
            await asyncio.sleep(10)
        return {"invoice": invoice["id"], "dust": dust_hash, "watched_seconds": RESCAN_WAIT_SECONDS}

    async def scenario_two_senders_split_one_invoice(self) -> dict[str, object]:
        """Two accounts pay half each: one invoice, two attributed payments, paid once, swept once."""
        half_wei = self.chain.to_wei("0.3")
        await self.chain.send(self.payer, to=self.second_payer.address, value_wei=self.chain.to_wei("0.35"))
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: two senders")
        first_hash = await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=half_wei)
        invoice = await self.wait_until_underpaid(invoice["id"])
        self.checks.require(invoice["amount_remaining"] == "0.3", message=f"remaining {invoice['amount_remaining']}")
        second_hash = await self.chain.send(self.second_payer, to=invoice["deposit_address"], value_wei=half_wei)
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
        first = await self.gateway.create_invoice("0.6", note="live e2e: batch payment 1")
        second = await self.gateway.create_invoice("0.6", note="live e2e: batch payment 2")
        calls = [
            (first["deposit_address"], False, amount_wei, b""),
            (second["deposit_address"], False, amount_wei, b""),
        ]
        batch_hash = await self.chain.send(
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
        inside = await self.gateway.create_invoice(
            "0.6", note="live e2e: inside the accuracy buffer", underpayment_tolerance_percent="1"
        )
        outside = await self.gateway.create_invoice(
            "0.6", note="live e2e: outside the accuracy buffer", underpayment_tolerance_percent="1"
        )
        await self.chain.send(self.payer, to=inside["deposit_address"], value_wei=self.chain.to_wei("0.594"))
        await self.chain.send(self.payer, to=outside["deposit_address"], value_wei=self.chain.to_wei("0.5939"))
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
        """The account cancels while a payment is on its way: either the cancel is a 400 (the watcher saw it) and the
        invoice is paid, or the cancel wins and the late money is swept and flagged by the rescan. Never lost."""
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: cancel while paying")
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
            return {"invoice": invoice["id"], "cancel": "answered 400", "status": invoice["status"]}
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
        invoice = await self.gateway.create_invoice("0.6", note="live e2e: a payment with too little gas")
        deposit = invoice["deposit_address"]
        first_hash = await self.chain.send(self.payer, to=deposit, value_wei=half_wei)
        invoice = await self.wait_until_underpaid(invoice["id"])
        third_party_sweep_hash = await self.sweep_as_a_third_party(invoice["id"], deposit=deposit)
        _, maximum_fee, tip = await self.chain.read_fees()
        # From the sweep call itself, not a pending read: a load-balanced endpoint's lagging node handed back a used
        # nonce and estimated 21,000 for a deposit whose clone it had not seen yet.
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
        # the gateway had not swept this deposit itself yet).
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="paid and all of it swept",
            condition=lambda current: self.gateway.is_paid_and_swept(current)
            and sum(
                Decimal(sweep["amount"]) for sweep in current["sweeps"] if sweep["amount"] is not None
            ) == Decimal("0.6"),
        )  # fmt: skip
        payment_hashes = [payment["transaction_hash"] for payment in invoice["payments"]]
        self.checks.require(payment_hashes == [first_hash, top_up_hash], message=f"payments {invoice['payments']}")
        self.checks.require(invoice["amount_received"] == "0.6", message=f"received {invoice['amount_received']}")
        if (top_up_receipt := await self.chain.read_receipt(top_up_hash)) is None:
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
        sweep_hash = await self.chain.send(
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
        invoice = await self.gateway.create_invoice("0.6", note=WATCHER_CRASH_NOTE)
        await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=self.chain.to_wei("0.6"))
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


class PolygonLiveRefundScenarios:
    """Overpaid invoices of the operator's own account, the only ones the float refunds on."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.live = live
        self.checks = live.checks
        self.chain = live.chain
        self.gateway = live.gateway
        self.database = live.database
        self.payer = live.accounts.payer
        self.nonce_races: list[asyncio.Task[None]] = []

    async def scenario_overpaid_refund_attempt_abandoned(self) -> dict[str, object]:
        """Overpay; the automatic refund's attempt is raced by another operator transaction at its nonce (the attempt
        abandoned): needs_owner with the amount reserved and no endless bumps, the owner's mark-paid takes no wrong
        transaction, mark-unpaid with the nonce-taking transaction as proof frees it with no automatic second refund, a
        wrong signer gets nothing and the payer's signed request pays it."""
        excess_pol = Decimal("10.5")
        await self.live.funds.require_refund_cover(excess_pol)
        invoice = await self.gateway.create_invoice(
            "0.6", note="live e2e: overpaid, refund attempt abandoned", refundable=True
        )
        invoice_id = invoice["id"]
        race: dict[str, object] = {}
        # Beside the payment: the refund's first attempt can come while this still waits for the payment's receipt. A
        # wait that fails does not end the racer, since the payment may still be mined.
        racer = asyncio.create_task(self.take_refund_nonce(invoice_id, race=race))
        self.nonce_races.append(racer)
        await self.chain.send(
            self.payer, to=invoice["deposit_address"], value_wei=self.chain.to_wei(str(Decimal("0.6") + excess_pol))
        )
        # wait, not await: a Ctrl-C here must not end a racer that may be about to send.
        await asyncio.wait([racer])
        self.checks.require("error" not in race, message=str(race.get("error")))
        attempt_hash, taking_hash = str(race["attempt"]), str(race["taking"])
        deadline = time.monotonic() + 120
        while (attempt_receipt := await self.chain.read_receipt(attempt_hash)) is None and (
            await self.chain.read_receipt(taking_hash)
        ) is None:
            self.checks.require(
                time.monotonic() < deadline, message="neither the attempt nor the nonce-taking transaction mined"
            )
            await asyncio.sleep(2)
        race["won"] = attempt_receipt is None
        self.live.log.write("race", **race)
        if not race["won"]:
            invoice = await self.wait_for_final_refund(invoice_id)
            return {"invoice": invoice_id, "race": race, "note": "the watcher's attempt mined first; refunded normally"}
        return {
            "race": race,
            **await self.settle_abandoned_refund(
                invoice_id, operation_id=int(str(race["operation_id"])), nonce_taking_hash=taking_hash
            ),
        }

    async def take_refund_nonce(self, invoice_id: str, *, race: dict[str, object]) -> None:
        """Send another operator transaction at the nonce of the refund's first attempt, as soon as that is stored, and
        tell ``race`` what happened."""
        deadline = time.monotonic() + 600  # finality, then the refund's first attempt
        async with await self.database.connect() as connection:
            while True:
                cursor = await connection.execute(
                    "SELECT o.id, o.nonce, a.transaction_hash, a.max_fee_per_gas FROM outgoing_attempts a JOIN "
                    "outgoing_operations o ON o.id = a.operation_id WHERE o.invoice_id = %s AND o.kind = 'refund' "
                    "ORDER BY a.id LIMIT 1", (invoice_id,))  # fmt: skip
                if (row := await cursor.fetchone()) is not None:
                    break
                if time.monotonic() > deadline:
                    race["error"] = "no refund attempt in 600 s"
                    return
                await asyncio.sleep(0.02)
        operation_id, nonce, attempt_hash, attempt_maximum_fee = row
        operator = self.live.accounts.operator
        raw_transaction, taking_hash = self.chain.sign_transaction(
            operator, nonce=int(nonce), to=operator.address, value_wei=0,
            maximum_fee=max(int(attempt_maximum_fee) * 2, 2_000 * GWEI), tip=1_500 * GWEI, gas=NATIVE_TRANSFER_GAS,
        )  # fmt: skip
        race.update(operation_id=operation_id, nonce=int(nonce), attempt=attempt_hash, taking=taking_hash,
                    taking_broadcast=await self.chain.broadcast_to_every_rpc(raw_transaction))  # fmt: skip

    async def finish_nonce_races(self) -> None:
        """A run does not end while a racer may still send."""
        if self.nonce_races:
            await asyncio.wait(self.nonce_races)

    async def settle_abandoned_refund(
        self, invoice_id: str, *, operation_id: int, nonce_taking_hash: str
    ) -> dict[str, object]:
        """The owner's half of an abandoned refund: needs_owner with the amount reserved, mark-paid does not take the
        nonce-taking transaction, mark-unpaid with it as proof frees the amount with no automatic second refund, a wrong
        signer gets nothing and the payer's signed request pays it. Also run alone (``settle_abandoned_refund``) to
        finish a run stopped after the race."""
        invoice = await self.gateway.wait_for_invoice(
            invoice_id, description="needs_owner", timeout_seconds=NEEDS_OWNER_WAIT_SECONDS,
            condition=lambda current: current["refunds"][-1]["status"] == "needs_owner",
        )  # fmt: skip
        self.checks.require(
            not invoice["refund_offer"]["is_available"],
            message=f"needs_owner must keep the amount reserved: {invoice['refund_offer']}",
        )
        excess_pol = Decimal(invoice["refunds"][-1]["amount"])
        excess_wei = self.chain.to_wei(str(excess_pol))
        attempt_count = await self.free_abandoned_amount(operation_id, nonce_taking_hash=nonce_taking_hash)
        await asyncio.sleep(10)  # a few watcher ticks: no automatic second refund to a sender that had one
        invoice = await self.gateway.read_invoice(invoice_id)
        self.checks.require(
            len(invoice["refunds"]) == 1,
            message=f"an automatic second refund followed mark-unpaid: {invoice['refunds']}",
        )
        self.checks.require(invoice["refund_offer"]["is_available"], message="the freed amount is not offered again")
        wrong_signer_reply = await self.gateway.request_signed_refund(invoice_id, signer=Account.create())
        self.checks.require(
            wrong_signer_reply.status_code == 400, message=f"a wrong signer got {wrong_signer_reply.status_code}"
        )
        payer_balance_before = await self.chain.read_native_balance(self.payer.address)
        second_reply = await self.gateway.request_signed_refund(invoice_id, signer=self.payer)
        self.checks.require(
            second_reply.status_code == 200,
            message=f"second refund request: {second_reply.status_code} {second_reply.text}",
        )
        invoice = await self.wait_for_final_refund(invoice_id)
        refunded_wei = await self.chain.wait_for_balance_change(
            lambda: self.chain.read_native_balance(self.payer.address), before=payer_balance_before,
            expected_change=excess_wei,
        )  # fmt: skip
        self.checks.require(
            refunded_wei == excess_wei, message=f"the payer got {refunded_wei} wei back, expected {excess_pol} POL"
        )
        return {"invoice": invoice_id, "attempts_on_abandoned_operation": attempt_count, "refunds": invoice["refunds"]}

    async def free_abandoned_amount(self, operation_id: int, *, nonce_taking_hash: str) -> int:
        """The owner's two commands; returns how many attempts the watcher made on the operation."""
        ((attempt_count,),) = await self.database.fetch_rows(
            "SELECT count(*) FROM outgoing_attempts WHERE operation_id = %s", parameters=(operation_id,)
        )
        self.checks.require(
            attempt_count <= 3, message=f"{attempt_count} attempts: the watcher kept bumping a used nonce"
        )
        wrong_paid_code, wrong_paid_output = await self.gateway.run_operator_cli(
            "refunds", "mark-paid", str(operation_id), "--transaction-hash", nonce_taking_hash
        )
        self.checks.require(
            wrong_paid_code == 1, message=f"mark-paid accepted the nonce-taking transaction: {wrong_paid_output}"
        )
        unpaid_code, unpaid_output = await self.gateway.run_operator_cli(
            "refunds", "mark-unpaid", str(operation_id), "--nonce-taken-by", nonce_taking_hash
        )
        self.checks.require(
            unpaid_code == 0 and "is now failed" in unpaid_output, message=f"mark-unpaid: {unpaid_output}"
        )
        return attempt_count

    async def wait_for_final_refund(self, invoice_id: str) -> dict:
        return await self.gateway.wait_for_invoice(
            invoice_id,
            description="final refund",
            condition=lambda current: current["refunds"][-1]["status"] == "final",
        )

    async def scenario_three_inputs_from_one_address(self) -> dict[str, object]:
        """One address pays in three parts: underpaid, still underpaid, then past the amount. Swept once, every input
        attributed to it; the excess goes back by itself once final if it is worth the minimum refund, else it goes to
        the destination with the rest."""
        excess_wei, input_wei = self.chain.to_wei("0.15"), self.chain.to_wei("0.25")
        invoice = await self.gateway.create_invoice(
            "0.6", note="live e2e: three inputs from one address", refundable=True
        )
        input_hashes = []
        for received_after in ("0.25", "0.5"):
            input_hashes.append(await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=input_wei))
            invoice = await self.gateway.wait_for_invoice(
                invoice["id"], description=f"underpaid with {received_after}",
                condition=lambda current, received=received_after: current["status"] == "underpaid"
                and current["amount_received"] == received,
            )  # fmt: skip
            self.checks.require(not invoice["sweeps"], message=f"an underpaid deposit was swept: {invoice['sweeps']}")
        # The 0.15 excess goes back by itself once final when it is worth the minimum refund, else to the destination.
        excess_refunded = await self.live.funds.is_refund_due(Decimal("0.15"))
        input_hashes.append(await self.chain.send(self.payer, to=invoice["deposit_address"], value_wei=input_wei))
        payer_balance_after_inputs = await self.chain.read_native_balance(self.payer.address)
        if excess_refunded:
            invoice = await self.gateway.wait_until_overpaid_and_refunded(invoice["id"])
            refunded_wei = await self.chain.wait_for_balance_change(
                lambda: self.chain.read_native_balance(self.payer.address), before=payer_balance_after_inputs,
                expected_change=excess_wei,
            )  # fmt: skip
            self.checks.require(
                refunded_wei == excess_wei, message=f"the payer got {refunded_wei} wei back, expected 0.15 POL"
            )
        else:
            invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
            self.checks.require(
                not invoice["refunds"], message=f"an excess under the minimum was refunded: {invoice['refunds']}"
            )
        self.checks.require(
            [payment["transaction_hash"] for payment in invoice["payments"]] == input_hashes,
            message=f"payments {invoice['payments']}",
        )
        self.checks.require(
            {payment["from_address"] for payment in invoice["payments"]} == {self.payer.address},
            message="an input attributed elsewhere",
        )
        self.checks.require(
            invoice["amount_received"] == "0.75" and [sweep["amount"] for sweep in invoice["sweeps"]] == ["0.75"],
            message=f"received {invoice['amount_received']}, sweeps {invoice['sweeps']}",
        )
        return {
            "invoice": invoice["id"],
            "inputs": input_hashes,
            "sweeps": invoice["sweeps"],
            "refunds": invoice["refunds"],
        }


class PolygonLiveTokenScenarios:
    """Token invoices: attributed from the Transfer log, topped up, and refunded from the token float."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.checks = live.checks
        self.chain = live.chain
        self.gateway = live.gateway
        self.operator = live.accounts.operator
        self.payer = live.accounts.payer

    async def scenario_usdc_paid_exactly(self) -> dict[str, object]:
        """A 1 USDC invoice paid exactly: attributed from the Transfer log, paid, swept to the destination."""
        invoice = await self.gateway.create_invoice("1", symbol="USDC", note="live e2e: USDC paid exactly")
        payment_hash = await self.pay(invoice, symbol="USDC", amount_text="1")
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        self.checks.require(
            [payment["transaction_hash"] for payment in invoice["payments"]] == [payment_hash],
            message=f"payments {invoice['payments']}",
        )
        self.checks.require(
            invoice["amount_received"] == "1" and [sweep["amount"] for sweep in invoice["sweeps"]] == ["1"],
            message=f"received {invoice['amount_received']}, sweeps {invoice['sweeps']}",
        )
        return {"invoice": invoice["id"], "payment": payment_hash, "sweeps": invoice["sweeps"]}

    async def scenario_usdt_underpaid_then_topped_up(self) -> dict[str, object]:
        """A 1 USDT invoice paid 0.4 (underpaid, left unswept), then topped up with 0.6: paid, swept once."""
        invoice = await self.gateway.create_invoice("1", symbol="USDT", note="live e2e: USDT underpaid then topped up")
        first_hash = await self.pay(invoice, symbol="USDT", amount_text="0.4")
        invoice = await self.gateway.wait_for_invoice(
            invoice["id"], description="underpaid",
            condition=lambda current: current["status"] == "underpaid" and current["amount_received"] == "0.4",
        )  # fmt: skip
        self.checks.require(invoice["amount_remaining"] == "0.6", message=f"remaining {invoice['amount_remaining']}")
        self.checks.require(not invoice["sweeps"], message=f"an underpaid deposit was swept: {invoice['sweeps']}")
        top_up_hash = await self.pay(invoice, symbol="USDT", amount_text="0.6")
        invoice = await self.gateway.wait_until_paid_and_swept(invoice["id"])
        self.checks.require(
            [payment["transaction_hash"] for payment in invoice["payments"]] == [first_hash, top_up_hash],
            message=f"payments {invoice['payments']}",
        )
        self.checks.require(
            [sweep["amount"] for sweep in invoice["sweeps"]] == ["1"], message=f"sweeps {invoice['sweeps']}"
        )
        return {"invoice": invoice["id"], "payments": [first_hash, top_up_hash], "sweeps": invoice["sweeps"]}

    async def scenario_usdc_overpaid_refunded_by_itself(self) -> dict[str, object]:
        """A 0.5 USDC invoice paid with 2: the 1.5 excess (over the 1 USD minimum refund) goes back to the payer by
        itself once final, from the operator's USDC float; the destination gets all 2."""
        excess_units = self.chain.to_token_units("1.5")
        if await self.chain.read_token_balance(self.operator.address, symbol="USDC") < excess_units:
            raise SkipTest("the USDC float cannot pay a 1.5 USDC refund")
        invoice = await self.gateway.create_invoice(
            "0.5", symbol="USDC", note="live e2e: USDC overpaid, refunded by itself", refundable=True
        )
        payer_balance_before = await self.chain.read_token_balance(self.payer.address, symbol="USDC")
        payment_hash = await self.pay(invoice, symbol="USDC", amount_text="2")
        invoice = await self.gateway.wait_until_overpaid_and_refunded(invoice["id"])
        refunded_units = await self.chain.wait_for_balance_change(
            lambda: self.chain.read_token_balance(self.payer.address, symbol="USDC"),
            before=payer_balance_before - self.chain.to_token_units("2"), expected_change=excess_units,
        )  # fmt: skip
        self.checks.require(
            refunded_units == excess_units, message=f"the payer got {refunded_units} base units back, expected 1.5 USDC"
        )
        self.checks.require(
            [(refund["amount"], refund["to_address"]) for refund in invoice["refunds"]]
            == [("1.5", self.payer.address)],
            message=f"refunds {invoice['refunds']}",
        )
        self.checks.require(
            [sweep["amount"] for sweep in invoice["sweeps"]] == ["2"], message=f"sweeps {invoice['sweeps']}"
        )
        return {"invoice": invoice["id"], "payment": payment_hash, "refunds": invoice["refunds"],
                "sweeps": invoice["sweeps"]}  # fmt: skip

    async def pay(self, invoice: dict, *, symbol: str, amount_text: str) -> str:
        return await self.chain.send_token(
            self.payer, symbol=symbol, to=invoice["deposit_address"], base_units=self.chain.to_token_units(amount_text)
        )


class PolygonLiveInputScenarios:
    """Requests the API must answer with an error. Nothing is paid."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.checks = live.checks
        self.gateway = live.gateway
        self.http_client = live.http_client
        self.operator = live.accounts.operator

    async def scenario_bad_input_never_errors_500(self) -> dict[str, object]:
        """Malformed and hostile bodies get a 4xx, never a 5xx."""
        base = {
            "price": {"amount": "1", "currency": "POL"},
            "accepted_assets": {CHAIN_KEY: ["POL"]},
            "destination_address": self.operator.address,
        }
        cases = {
            "zero": {**base, "price": {"amount": "0", "currency": "POL"}},
            "negative": {**base, "price": {"amount": "-1", "currency": "POL"}},
            "exponent": {**base, "price": {"amount": "1e3", "currency": "POL"}},
            "beyond_decimals": {**base, "price": {"amount": "1.0000000000000000001", "currency": "POL"}},
            "huge_crypto": {**base, "price": {"amount": "9" * 39, "currency": "POL"}},
            "huge_fiat": {**base, "price": {"amount": "9" * 30, "currency": "USD"}},
            "fiat_three_decimals": {**base, "price": {"amount": "1.005", "currency": "USD"}},
            "unknown_asset": {
                **base,
                "price": {"amount": "1", "currency": "DOGE"},
                "accepted_assets": {CHAIN_KEY: ["DOGE"]},
            },
            "unknown_chain": {**base, "accepted_assets": {"ethereum": ["POL"]}},
            "no_accepted_assets": {**base, "accepted_assets": {}},
            "asset_currency_mismatch": {**base, "price": {"amount": "1", "currency": "USDC"}},
            "underpayment_tolerance_too_high": {**base, "underpayment_tolerance_percent": "5.01"},
            "lifetime_too_short": {**base, "lifetime_seconds": 299},
            "destination_not_an_address": {**base, "destination_address": "0x123"},
            "destination_zero_address": {**base, "destination_address": "0x" + "0" * 40},
            "note_too_long": {**base, "note": "x" * 501},
            "below_minimum_sweep": {**base, "price": {"amount": "0.4", "currency": "POL"}},
            "fiat_below_one_dollar": {**base, "price": {"amount": "0.99", "currency": "USD"}},
            "webhook_url_is_unknown": {**base, "webhook_url": "https://example.com/hook"},
            "accuracy_percent_is_unknown": {**base, "accuracy_percent": "1"},
            "price_outside_its_object": {
                "amount": "1",
                "currency": "POL",
                "accepted_assets": {CHAIN_KEY: ["POL"]},
                "destination_address": self.operator.address,
            },
        }
        statuses = {}
        for name, request_body in cases.items():
            reply = await self.http_client.post(
                f"{API_URL}/invoices", headers=self.gateway.account_headers, json=request_body
            )
            statuses[name] = reply.status_code
            if reply.status_code == 201:
                await self.http_client.post(
                    f"{API_URL}/invoices/{reply.json()['id']}/cancel", headers=self.gateway.account_headers
                )
        public_cases = {
            "refund_bad_nonce": (
                "/public/invoices/inv_doesnotexist0000000000/refund-requests",
                {"nonce": "z", "signature": "0x"},
            ),
            "refund_unknown_invoice": ("/public/invoices/inv_doesnotexist0000000000/refund-offers", {}),
            "payment_option_unknown_invoice": (
                "/public/invoices/inv_doesnotexist0000000000/payment-option",
                {"asset_symbol": "POL"},
            ),
            "public_without_receiver": ("/public/invoices", {"price": {"amount": "5", "currency": "USD"}}),
            "public_below_one_dollar": (
                "/public/invoices",
                {"price": {"amount": "0.5", "currency": "USD"}, "destination_address": self.operator.address},
            ),
        }
        for name, (route, request_body) in public_cases.items():
            statuses[name] = (await self.http_client.post(f"{API_URL}{route}", json=request_body)).status_code
            await asyncio.sleep(6.5)
        signed_out_reply = await self.http_client.post(f"{API_URL}/invoices", json=base)
        statuses["no_session"] = signed_out_reply.status_code
        wrong_key_reply = await self.http_client.post(
            f"{API_URL}/invoices", json=base, headers={"Authorization": "Bearer pay_wrong"}
        )
        statuses["bearer_key_only"] = wrong_key_reply.status_code
        server_errors = {name: status for name, status in statuses.items() if status >= 500}
        accepted = {name: status for name, status in statuses.items() if status < 400}
        self.checks.require(
            not server_errors and not accepted, message=f"server errors {server_errors}, accepted {accepted}"
        )
        return {"statuses": statuses}
