"""Fork e2e scenarios of ``polygon_fork_flow.py``: refunds from the operator float."""

import asyncio
import time

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from fork_chains import DEV_ADDRESSES, DEV_PRIVATE_KEYS
from fork_stack import ForkStack
import httpx
from json_documents import JSONDocuments
from pydantic import BaseModel


class AbandonedRefund(BaseModel):
    """An automatic refund whose only attempt lost its nonce to another operator transaction."""

    invoice_id: str
    operation_id: str
    attempt_hash: str
    nonce_taking_hash: str


class InvoiceRefunds:
    """A payer's signed refund request, and an automatic refund made to lose its nonce."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.database = stack.database
        self.documents = JSONDocuments()

    async def request_signed(self, invoice_id: str, *, payer: LocalAccount) -> httpx.Response:
        """Ask for an offer, sign the payer's with ``personal_sign`` and send the request. Another caller asking for an
        offer meanwhile gets the same nonce back: it cannot void the one the payer is signing."""
        offer_reply = await self.http_client.post(f"{self.api.url}/public/invoices/{invoice_id}/refund-offers")
        self.checks.require(
            offer_reply.status_code == 200, message=f"refund-offers: {offer_reply.status_code} {offer_reply.text}"
        )
        offer = next(item for item in offer_reply.json()["items"] if item["to_address"] == payer.address)
        second_reply = await self.http_client.post(f"{self.api.url}/public/invoices/{invoice_id}/refund-offers")
        second_offer = next(item for item in second_reply.json()["items"] if item["to_address"] == payer.address)
        self.checks.require(
            second_offer["nonce"] == offer["nonce"], message="a second refund-offers call replaced the payer's nonce"
        )
        signature = Account.sign_message(encode_defunct(text=offer["message"]), private_key=payer.key).signature
        return await self.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/refund-requests",
            json={"nonce": offer["nonce"], "signature": "0x" + signature.hex().removeprefix("0x")},
        )

    async def abandon_automatic_attempt(self, *, payer: LocalAccount, note: str) -> AbandonedRefund:
        """An overpaid invoice whose automatic refund's only attempt loses its nonce to another operator transaction.
        The watcher ends it as ``needs_owner`` ``NONCE_TAKEN_ELSEWHERE_AFTER`` (5 min) after the attempt;
        ``GatewayDatabase.age_attempts`` skips that wait."""
        operator = Account.from_key(DEV_PRIVATE_KEYS[0])
        operator_balance = await self.chain.read_native_balance(operator.address)
        # A float too small for the refund holds it as waiting_for_float until the race is set up.
        await self.chain.call("anvil_setBalance", operator.address, hex(2 * self.network.native_unit_wei))
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=self.stack.operator_destination_address,
            note=note,
        )
        invoice_id = str(invoice["id"])
        try:
            await self.chain.pay_native(
                str(invoice["deposit_address"]), sender=payer.address, value_wei=40 * self.network.native_unit_wei
            )
            await self.api.wait_for_invoice(
                invoice_id,
                description="swept, refund waiting for float",
                condition=lambda current: (
                    self.api.is_last_sweep_final(current)
                    and [refund["status"] for refund in self.documents.read_objects(current, "refunds")]
                    == ["waiting_for_float"]
                ),
            )
            await self.chain.pause_mining()
        finally:
            await self.chain.call("anvil_setBalance", operator.address, hex(operator_balance))
        try:
            deadline = time.monotonic() + 30
            while not (
                attempt_row := await self.database.run_sql(
                    "SELECT o.id, o.nonce, a.transaction_hash FROM outgoing_operations o JOIN outgoing_attempts a ON "
                    f"a.operation_id = o.id WHERE o.invoice_id = '{invoice_id}' AND o.kind = 'refund' ORDER BY a.id LIMIT 1",
                )
            ):
                self.checks.require(time.monotonic() < deadline, message="the watcher signed no refund attempt in 30 s")
                await asyncio.sleep(0.5)
            operation_id, nonce_text, attempt_hash = attempt_row.split("|")
            # The operator key used elsewhere at the same nonce, with fees no bump reaches: the attempt is abandoned. The
            # same nonce, so the key's nonce never passes what the allocator handed out and the key is not frozen.
            latest_block = await self.chain.call("eth_getBlockByNumber", "latest", False)
            base_fee = int(str(self.documents.read_value(latest_block, "baseFeePerGas")), 16)
            tip = 2_000 * 10**9
            taking = operator.sign_transaction(
                {
                    "type": 2,
                    "chainId": self.network.chain_id,
                    "nonce": int(nonce_text),
                    "to": Account.create().address,
                    "value": 0,
                    "gas": 21_000,
                    "maxPriorityFeePerGas": tip,
                    "maxFeePerGas": 4 * base_fee + tip,
                }
            )
            taking_hash = str(
                await self.chain.call("eth_sendRawTransaction", "0x" + taking.raw_transaction.hex().removeprefix("0x"))
            )
            await self.chain.call("evm_mine")
        finally:
            await self.chain.resume_mining()
        self.checks.require(
            (await self.chain.wait_for_receipt(taking_hash))["status"] == "0x1",
            message="the nonce-taking transaction failed",
        )
        self.checks.require(
            await self.chain.call("eth_getTransactionReceipt", attempt_hash) is None,
            message="the abandoned refund attempt mined",
        )
        return AbandonedRefund(
            invoice_id=invoice_id, operation_id=operation_id, attempt_hash=attempt_hash, nonce_taking_hash=taking_hash
        )


class RefundScenarios:
    """Refunds that are abandoned, wait for the float, reach an account with code or wait for the payment window."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.http_client = stack.http_client
        self.database = stack.database
        self.compose = stack.compose
        self.refunds = InvoiceRefunds(stack)
        self.documents = JSONDocuments()
        self.abandoned_refund_payer = stack.accounts.create()
        self.float_payer = stack.accounts.create()
        self.eip7702_payer = stack.accounts.create()
        self.underpaid_payer = stack.accounts.create()

    async def scenario_refund_attempt_abandoned(self) -> dict[str, object]:
        """The automatic refund's attempt loses its nonce to another operator transaction: ``needs_owner`` with the
        amount reserved and no endless bumps, the operator's ``mark-paid`` takes no wrong transaction, ``mark-unpaid``
        takes neither no proof nor the attempt's own hash and frees it with ``--nonce-taken-by`` the nonce-taking
        transaction, no automatic second refund follows, and the payer's signed request pays it."""
        payer = self.abandoned_refund_payer
        abandoned = await self.refunds.abandon_automatic_attempt(payer=payer, note="e2e abandoned refund attempt")
        invoice_id, operation_id = abandoned.invoice_id, abandoned.operation_id
        # Past two of the chain's fee bumps (20 s): the count below shows that a used nonce gets none.
        await asyncio.sleep(45)
        await self.database.age_attempts(operation_id)
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="needs_owner",
            condition=lambda current: self.documents.read_value(current, "refunds", -1, "status") == "needs_owner",
            timeout_seconds=60,
        )
        self.checks.require(
            not self.documents.read_value(invoice, "refund_offer", "is_available"),
            message=f"needs_owner must keep the amount reserved: {invoice['refund_offer']}",
        )
        attempt_count = int(
            await self.database.run_sql(f"SELECT count(*) FROM outgoing_attempts WHERE operation_id = {operation_id}")
        )
        self.checks.require(
            attempt_count <= 3, message=f"{attempt_count} attempts: the watcher kept bumping a used nonce"
        )
        await self.database.wait_for_account_events(invoice_id, expected_types={"refund.needs_owner"})
        mark_paid_code, mark_paid_output = await self.compose.run_operator_cli(
            "refunds", "mark-paid", operation_id, "--transaction-hash", abandoned.nonce_taking_hash
        )
        self.checks.require(
            mark_paid_code == 1 and "base units to" in mark_paid_output,
            message="mark-paid accepted a transaction that paid nobody",
        )
        # mark-unpaid needs positive proof that another transaction took the nonce: no flag, or the
        # abandoned attempt's own hash, is an error; the nonce-taking transaction (finalized by now) is accepted.
        no_proof_code, no_proof_output = await self.compose.run_operator_cli("refunds", "mark-unpaid", operation_id)
        self.checks.require(
            no_proof_code == 1 and "--nonce-taken-by" in no_proof_output,
            message=f"mark-unpaid without --nonce-taken-by was no error: {no_proof_output[-400:]}",
        )
        own_attempt_code, own_attempt_output = await self.compose.run_operator_cli(
            "refunds", "mark-unpaid", operation_id, "--nonce-taken-by", abandoned.attempt_hash
        )
        self.checks.require(
            own_attempt_code == 1 and "own attempts" in own_attempt_output,
            message=f"mark-unpaid accepted the abandoned attempt as proof: {own_attempt_output[-400:]}",
        )
        mark_unpaid_code, mark_unpaid_output = await self.compose.run_operator_cli(
            "refunds", "mark-unpaid", operation_id, "--nonce-taken-by", abandoned.nonce_taking_hash
        )
        self.checks.require(
            mark_unpaid_code == 0 and "is now failed" in mark_unpaid_output,
            message=f"mark-unpaid: {mark_unpaid_output[-400:]}",
        )
        await asyncio.sleep(6)  # a few ticks: no automatic second refund to a sender that had one
        invoice = await self.api.read_invoice(invoice_id)
        self.checks.require(
            len(self.documents.read_list(invoice, "refunds")) == 1,
            message=f"an automatic second refund followed mark-unpaid: {invoice['refunds']}",
        )
        self.checks.require(
            bool(self.documents.read_value(invoice, "refund_offer", "is_available")),
            message=f"the freed amount is not offered again: {invoice['refund_offer']}",
        )
        payer_balance_before = await self.chain.read_native_balance(payer.address)
        second_request = await self.refunds.request_signed(invoice_id, payer=payer)
        self.checks.require(
            second_request.status_code == 200,
            message=f"second refund request: {second_request.status_code} {second_request.text}",
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final refund", condition=self.api.is_last_refund_final
        )
        refunded_wei = await self.chain.read_native_balance(payer.address) - payer_balance_before
        self.checks.require(
            refunded_wei == 38 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, expected 38 {self.network.native_symbol}",
        )
        self.checks.require(
            self.documents.read_value(invoice, "refund_offer", "unavailable_reason") == "already_refunded",
            message=f"refund offer {invoice['refund_offer']}",
        )
        await self.database.wait_for_account_events(invoice_id, expected_types={"invoice.refunded"})
        return {
            "invoice_id": invoice_id,
            "abandoned_attempt": abandoned.attempt_hash,
            "nonce_taken_by": abandoned.nonce_taking_hash,
            "attempts_on_abandoned_operation": attempt_count,
            "refunded_wei": refunded_wei,
            "refunds": invoice["refunds"],
            "account_events": await self.database.read_account_event_types(invoice_id),
        }

    async def scenario_refund_beyond_the_float_waits_while_sweeps_go_on(self) -> dict[str, object]:
        """An automatic refund larger than the operator float waits as ``waiting_for_float`` and a sweep made after it
        still goes out; topped up, the float pays the refund. (Its gas estimate's "insufficient funds" wedged every
        operation.)"""
        payer = self.float_payer
        operator = DEV_ADDRESSES[0]
        operator_balance = await self.chain.read_native_balance(operator)
        await self.chain.call("anvil_setBalance", operator, hex(2 * self.network.native_unit_wei))
        try:
            overpaid = await self.api.create_invoice(
                amount="2",
                currency=self.network.native_symbol,
                asset_symbols=[self.network.native_symbol],
                destination_address=self.stack.operator_destination_address,
                note="e2e refund beyond the float",
            )
            overpaid_id = str(overpaid["id"])
            await self.chain.pay_native(
                str(overpaid["deposit_address"]), sender=payer.address, value_wei=40 * self.network.native_unit_wei
            )
            await self.api.wait_for_invoice(
                overpaid_id,
                description="swept, refund waiting for float",
                condition=lambda current: (
                    self.api.is_last_sweep_final(current)
                    and [refund["status"] for refund in self.documents.read_objects(current, "refunds")]
                    == ["waiting_for_float"]
                ),
            )
            later = await self.api.create_invoice(
                amount="2",
                currency=self.network.native_symbol,
                asset_symbols=[self.network.native_symbol],
                destination_address=Account.create().address,
                note="e2e sweep after a refund beyond the float",
            )
            await self.chain.pay_native(
                str(later["deposit_address"]), sender=payer.address, value_wei=2 * self.network.native_unit_wei
            )
            later = await self.api.wait_for_invoice(
                str(later["id"]), description="the later sweep", condition=self.api.is_last_sweep_final
            )
            payer_balance_before = await self.chain.read_native_balance(payer.address)
        finally:
            await self.chain.call("anvil_setBalance", operator, hex(operator_balance))
        overpaid = await self.api.wait_for_invoice(
            overpaid_id, description="final refund", condition=self.api.is_last_refund_final
        )
        refunded_wei = await self.chain.read_native_balance(payer.address) - payer_balance_before
        self.checks.require(
            refunded_wei == 38 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, expected 38 {self.network.native_symbol}",
        )
        await self.database.wait_for_account_events(
            overpaid_id, expected_types={"refund.waiting_for_float", "invoice.refunded"}
        )
        return {"overpaid_invoice": overpaid_id, "later_invoice": later["id"], "refunds": overpaid["refunds"],
                "account_events": await self.database.read_account_event_types(overpaid_id)}  # fmt: skip

    async def scenario_refund_to_an_eip7702_account(self) -> dict[str, object]:
        """The payer is an EIP-7702 account (code ``0xef0100`` + delegate): receiving POL runs code, so 21,000 gas
        reverts. The automatic refund must still arrive."""
        payer = self.eip7702_payer
        delegate = Account.create().address
        await self.chain.call("anvil_setCode", delegate, "0x00")  # STOP: accepts any call with value
        await self.chain.call("anvil_setCode", payer.address, "0xef0100" + delegate.removeprefix("0x").lower())
        invoice = await self.api.create_invoice(
            amount="2",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=self.stack.operator_destination_address,
            note="e2e refund to an EIP-7702 account",
        )
        invoice_id = str(invoice["id"])
        await self.chain.pay_native(
            str(invoice["deposit_address"]), sender=payer.address, value_wei=40 * self.network.native_unit_wei
        )
        payer_balance_before = await self.chain.read_native_balance(payer.address)
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final refund", condition=self.api.is_last_refund_final
        )
        refunded_wei = await self.chain.read_native_balance(payer.address) - payer_balance_before
        self.checks.require(
            refunded_wei == 38 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, expected 38 {self.network.native_symbol}",
        )
        gas_limit = await self.database.run_sql(
            "SELECT a.gas_limit FROM outgoing_attempts a JOIN outgoing_operations o ON o.id = a.operation_id "
            f"WHERE o.invoice_id = '{invoice_id}' AND o.kind = 'refund' ORDER BY a.id DESC LIMIT 1",
        )
        return {"invoice_id": invoice_id, "refunds": invoice["refunds"], "refund_gas_limit": gas_limit.strip()}

    async def scenario_underpaid_refund_only_after_the_payment_window(self) -> dict[str, object]:
        """Underpaid: no refund while the payment window is open (top-ups only); after it, the sender's signed request
        pays it back once, a replay and a wrong signer are errors, and the deposit goes to the destination."""
        payer = self.underpaid_payer
        destination = self.stack.operator_destination_address
        destination_balance_before = await self.chain.read_native_balance(destination)
        invoice = await self.api.create_invoice(
            amount="40",
            currency=self.network.native_symbol,
            asset_symbols=[self.network.native_symbol],
            destination_address=destination,
            note="e2e underpaid refund after the window",
        )
        invoice_id = str(invoice["id"])
        await self.chain.pay_native(
            str(invoice["deposit_address"]), sender=payer.address, value_wei=20 * self.network.native_unit_wei
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
        )
        self.checks.require(
            self.documents.read_value(invoice, "refund_offer", "unavailable_reason") == "payment_window_open",
            message=f"refund offer {invoice['refund_offer']}",
        )
        early_reply = await self.http_client.post(f"{self.api.url}/public/invoices/{invoice_id}/refund-offers")
        self.checks.require(
            early_reply.status_code >= 400,
            message=f"a refund-offers call inside the payment window got {early_reply.status_code}",
        )
        # The fork cannot wait out a real window; the window ends in the database instead.
        await self.database.run_sql(
            f"UPDATE invoices SET expires_at = now() - interval '1 day' WHERE id = '{invoice_id}'"
        )
        offer_reply = await self.http_client.post(f"{self.api.url}/public/invoices/{invoice_id}/refund-offers")
        self.checks.require(
            offer_reply.status_code == 200,
            message=f"refund-offers after the window: {offer_reply.status_code} {offer_reply.text}",
        )
        offer = next(item for item in offer_reply.json()["items"] if item["to_address"] == payer.address)
        wrong_signature = Account.sign_message(
            encode_defunct(text=offer["message"]), private_key=Account.create().key
        ).signature
        wrong_reply = await self.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/refund-requests",
            json={"nonce": offer["nonce"], "signature": "0x" + wrong_signature.hex().removeprefix("0x")},
        )
        self.checks.require(wrong_reply.status_code == 400, message=f"a wrong signer got {wrong_reply.status_code}")
        payer_balance_before = await self.chain.read_native_balance(payer.address)
        signature = Account.sign_message(encode_defunct(text=offer["message"]), private_key=payer.key).signature
        request_body = {"nonce": offer["nonce"], "signature": "0x" + signature.hex().removeprefix("0x")}
        refund_reply = await self.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/refund-requests", json=request_body
        )
        self.checks.require(
            refund_reply.status_code == 200, message=f"refund-requests: {refund_reply.status_code} {refund_reply.text}"
        )
        replay_reply = await self.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/refund-requests", json=request_body
        )
        self.checks.require(
            replay_reply.status_code >= 400, message=f"a replayed refund request got {replay_reply.status_code}"
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="final refund and sweep",
            condition=lambda current: self.api.is_last_refund_final(current) and self.api.is_last_sweep_final(current),
        )
        refunded_wei = await self.chain.read_native_balance(payer.address) - payer_balance_before
        self.checks.require(
            refunded_wei == 20 * self.network.native_unit_wei,
            message=f"payer got {refunded_wei} wei back, expected 20 {self.network.native_symbol}",
        )
        destination_balance = await self.chain.read_native_balance(destination) - destination_balance_before
        self.checks.require(
            destination_balance == 20 * self.network.native_unit_wei,
            message=f"destination got {destination_balance} wei, expected 20 {self.network.native_symbol}",
        )
        return {"invoice_id": invoice_id, "status": invoice["status"], "refunds": invoice["refunds"],
                "replay_status": replay_reply.status_code, "wrong_signer_status": wrong_reply.status_code}  # fmt: skip
