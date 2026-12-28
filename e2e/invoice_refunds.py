"""Refunds the fork e2e's scenarios set off."""

import asyncio
import time

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from fork_stack import ForkStack
import httpx
from json_documents import JsonDocuments
from pydantic import BaseModel
from stack_accounts import DEV_PRIVATE_KEYS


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
        self.documents = JsonDocuments()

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
        The watcher ends it as ``needs_owner`` ``NONCE_TAKEN_ELSEWHERE_AFTER`` (5 min) after the attempt; ``SettlementRecords.age_attempts`` skips that wait."""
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
            await self.chain.wait_for_receipt(
                await self.chain.send_transaction(
                    sender=payer.address,
                    to=str(invoice["deposit_address"]),
                    value_wei=40 * self.network.native_unit_wei,
                ),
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
            attempt_row = ""
            while not attempt_row:
                self.checks.require(time.monotonic() < deadline, message="the watcher signed no refund attempt in 30 s")
                await asyncio.sleep(0.5)
                attempt_row = await self.database.run_sql(
                    "SELECT o.id, o.nonce, a.transaction_hash FROM outgoing_operations o JOIN outgoing_attempts a ON "
                    f"a.operation_id = o.id WHERE o.invoice_id = '{invoice_id}' AND o.kind = 'refund' ORDER BY a.id LIMIT 1",
                )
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
