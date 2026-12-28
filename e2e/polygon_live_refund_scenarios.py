"""POL refunds from the operator's float, on live Polygon."""

import asyncio
from decimal import Decimal
import time

from eth_account import Account
from polygon_live_chain import GWEI, NATIVE_TRANSFER_GAS
from polygon_live_run import PolygonLiveRun

# Five minutes of nonce-taken wait, then every endpoint's receipt check; public endpoints time out.
NEEDS_OWNER_WAIT_SECONDS = 900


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
        abandoned): needs_owner with the amount reserved and no endless bumps, the owner's mark-paid refuses the wrong
        transaction, mark-unpaid with the nonce-taking transaction as proof frees it with no automatic second refund, a
        wrong signer is refused and the payer's signed request pays it."""
        excess_pol = Decimal("10.5")
        await self.live.funds.require_refund_cover(excess_pol)
        invoice = await self.gateway.create_pol_invoice(
            "0.6", note="live e2e: overpaid, refund attempt abandoned", refundable=True
        )
        invoice_id = invoice["id"]
        race: dict[str, object] = {}
        # Beside the payment: the refund's first attempt can come while this still waits for the payment's receipt. A
        # wait that fails does not end the racer, since the payment may still be mined.
        racer = asyncio.create_task(self.take_refund_nonce(invoice_id, race=race))
        self.nonce_races.append(racer)
        await self.chain.send_native(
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
        """The owner's half of an abandoned refund: needs_owner with the amount reserved, mark-paid refuses the
        nonce-taking transaction, mark-unpaid with it as proof frees the amount with no automatic second refund, a wrong
        signer is refused and the payer's signed request pays it. Also run alone (``settle_abandoned_refund``) to finish
        a run stopped after the race."""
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
        invoice = await self.gateway.create_pol_invoice(
            "0.6", note="live e2e: three inputs from one address", refundable=True
        )
        input_hashes = []
        for received_after in ("0.25", "0.5"):
            input_hashes.append(
                await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=input_wei)
            )
            invoice = await self.gateway.wait_for_invoice(
                invoice["id"], description=f"underpaid with {received_after}",
                condition=lambda current, received=received_after: current["status"] == "underpaid"
                and current["amount_received"] == received,
            )  # fmt: skip
            self.checks.require(not invoice["sweeps"], message=f"an underpaid deposit was swept: {invoice['sweeps']}")
        # The 0.15 excess goes back by itself once final when it is worth the minimum refund, else to the destination.
        excess_refunded = await self.live.funds.is_refund_due(Decimal("0.15"))
        input_hashes.append(
            await self.chain.send_native(self.payer, to=invoice["deposit_address"], value_wei=input_wei)
        )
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
