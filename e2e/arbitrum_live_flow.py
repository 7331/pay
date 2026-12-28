"""Real Arbitrum One pay-through, invoked by hand through run_arbitrum_live_flow.sh.

Pays native ETH, USDT0 through a quantity link, and a USDC overpayment whose excess is refunded. Float refunds are only
for an operator account's own invoices, so the overpaid one is made with that account's API token
(PAY_LIVE_OPERATOR_API_TOKEN, read by the wrapper from the file PAY_LIVE_OPERATOR_API_TOKEN_FILE names; never printed);
with none set the overpayment is skipped and the run says so. Every payer key is derived from the operator key so
another run recovers leftovers after a crash. Operator sends allocate their nonce in Postgres before signing, exactly as
the watcher does. No key, cookie or request body is logged.

The wrapper mounts this file beside copies of the modules it imports: every arbitrum_live_*.py and live_*.py,
flow_checks.py and json_documents.py. One named otherwise must be added to the wrapper.
"""

import argparse
import asyncio
from decimal import Decimal
import sys
import time

from arbitrum_live_chain import TOKEN_ADDRESSES, ArbitrumLiveChain
from arbitrum_live_gateway import API_URL, ArbitrumLiveGateway
from arbitrum_live_operator import CHAIN_KEY, ArbitrumLiveOperator
from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import keccak
from flow_checks import FlowChecks
import httpx
from live_database import LiveDatabase
from live_flow_log import LiveFlowLog
from live_flow_settings import ArbitrumLiveSettings
import uvloop

PAY_THROUGH_TIMEOUT_SECONDS = 3600


class ArbitrumLiveFlow:
    """Three payments on production, or the wait for those of an earlier run. Whatever ends the payments, Ctrl-C
    included, the payer's leftovers go back and then the throwaway account is deleted."""

    def __init__(self, settings: ArbitrumLiveSettings) -> None:
        self.settings = settings
        self.checks = FlowChecks()
        self.log = LiveFlowLog(shows_time=False)
        operator_account: LocalAccount = Account.from_key(settings.operator_private_key.get_secret_value())
        self.operator_address = operator_account.address
        self.payer: LocalAccount = Account.from_key(
            keccak(bytes(operator_account.key) + b"pay-7331 arbitrum live e2e payer")
        )
        self.database = LiveDatabase(settings.database_url.get_secret_value())
        self.http_client = httpx.AsyncClient(timeout=20, trust_env=False)
        self.chain = ArbitrumLiveChain(self.http_client)
        self.operator = ArbitrumLiveOperator(operator_account, chain=self.chain, database=self.database, log=self.log)
        self.gateway = ArbitrumLiveGateway(settings, http_client=self.http_client)

    async def run(self, *, resumed_invoice_ids: list[str], refund_invoice_id: str | None) -> None:
        try:
            if resumed_invoice_ids:
                await self.resume(resumed_invoice_ids, refund_invoice_id=refund_invoice_id)
            else:
                await self.pay_through()
        finally:
            # Deleting a test account removes its credentials and sessions; invoice rows and chain evidence stay.
            if self.settings.account_username:
                await self.database.fetch_rows(
                    "DELETE FROM accounts WHERE username=%s RETURNING id", parameters=(self.settings.account_username,)
                )
            await self.http_client.aclose()

    async def resume(self, invoice_ids: list[str], *, refund_invoice_id: str | None) -> None:
        self.checks.require(refund_invoice_id in invoice_ids, message="resume must include the overpaid invoice")
        invoices = [{"id": invoice_id, "expect_refund": invoice_id == refund_invoice_id} for invoice_id in invoice_ids]
        await self.wait_for_paid_and_settled_invoices(invoices)
        await self.verify_final_invoices(invoices)
        await self.return_payer_leftovers()

    async def pay_through(self) -> None:
        self.checks.require(await self.chain.is_expected_chain(), message="RPC answered the wrong chain")
        await self.operator.recover_unused_nonces()
        await self.operator.require_idle_with_float()
        await self.fund_payer()
        try:
            invoices = [await self.pay_native_invoice(), await self.pay_link_invoice()]
            if self.settings.operator_api_token.get_secret_value():
                invoices.append(await self.overpay_operator_invoice())
            else:
                self.log.write(
                    "overpayment_skipped",
                    reason="PAY_LIVE_OPERATOR_API_TOKEN is not set: only an operator account's invoices get float refunds",
                )
            await self.wait_for_paid_and_settled_invoices(invoices)
            await self.verify_final_invoices(invoices)
        finally:
            await self.return_payer_leftovers()

    async def fund_payer(self) -> None:
        """Gas first, so a crashed run's leftovers can go back before this run's money comes."""
        await self.fund_payer_gas()
        await self.return_payer_leftovers()
        await self.fund_payer_gas()
        for symbol, base_units in [("USDC", 2_500_000), ("USDT", 2_000_000)]:
            transaction_hash = await self.operator.send(
                destination=TOKEN_ADDRESSES[symbol],
                amount_wei=0,
                call_data=self.chain.build_token_transfer(self.payer.address, base_units=base_units),
            )
            self.log.write("payer_token_funded", symbol=symbol, transaction=transaction_hash)

    async def fund_payer_gas(self) -> None:
        transaction_hash = await self.operator.send(destination=self.payer.address, amount_wei=10**15)
        self.log.write("payer_native_funded", transaction=transaction_hash)

    async def pay_native_invoice(self) -> dict:
        invoice = await self.gateway.create_chosen_invoice(
            symbol="ETH", destination=self.operator_address, note="live e2e: Arbitrum native"
        )
        amount_wei = int(Decimal(invoice["amount_due"]).scaleb(18))
        transaction_hash = await self.chain.send_from_payer(
            self.payer, destination=invoice["deposit_address"], amount_wei=amount_wei
        )
        self.log.write("native_payment_sent", invoice=invoice["id"], transaction=transaction_hash)
        return invoice

    async def pay_link_invoice(self) -> dict:
        """USDT0 through a quantity link for one payer, which then refuses a second."""
        link = await self.gateway.request(
            "POST",
            path="/payment-links",
            expected_status=201,
            body={
                "price": {"amount": "1", "currency": "USD"},
                "accepted_assets": {"polygon": ["USDT"], CHAIN_KEY: ["USDT"]},
                "quantity": 1,
                "destination_address": self.operator_address,
                "note": "live e2e: Arbitrum quantity link",
            },
        )
        link_invoices_path = f"/public/payment-links/{link['id']}/invoices"
        invoice = await self.gateway.request(
            "POST",
            path=link_invoices_path,
            expected_status=201,
            body={"chain_id": CHAIN_KEY, "asset_symbol": "USDT"},
        )
        base_units = int(Decimal(invoice["amount_due"]).scaleb(6))
        transaction_hash = await self.send_payer_token(
            "USDT", recipient=invoice["deposit_address"], base_units=base_units
        )
        refusal = await self.http_client.post(
            API_URL + link_invoices_path,
            headers=self.gateway.account_headers,
            json={"chain_id": "polygon", "asset_symbol": "USDT"},
        )
        self.checks.require(refusal.status_code == 400, message="quantity link allowed a second payer")
        self.log.write("quantity_payment_sent", invoice=invoice["id"], transaction=transaction_hash, sold_out=True)
        return invoice

    async def overpay_operator_invoice(self) -> dict:
        if self.settings.refundable_destination is None:
            raise KeyError("PAY_DEFAULT_DESTINATION_ADDRESS")
        invoice = await self.gateway.create_chosen_invoice(
            symbol="USDC",
            destination=self.settings.refundable_destination,
            note="live e2e: Arbitrum overpay",
            by_operator_account=True,
        )
        transaction_hash = await self.send_payer_token(
            "USDC", recipient=invoice["deposit_address"], base_units=2_500_000
        )
        invoice["expect_refund"] = True
        self.log.write("overpayment_sent", invoice=invoice["id"], transaction=transaction_hash)
        return invoice

    async def send_payer_token(self, symbol: str, *, recipient: str, base_units: int) -> str:
        return await self.chain.send_from_payer(
            self.payer,
            destination=TOKEN_ADDRESSES[symbol],
            amount_wei=0,
            call_data=self.chain.build_token_transfer(recipient, base_units=base_units),
        )

    async def return_payer_leftovers(self) -> None:
        for symbol in TOKEN_ADDRESSES:
            token_balance = await self.chain.read_token_balance(self.payer.address, symbol=symbol)
            if token_balance:
                transaction_hash = await self.send_payer_token(
                    symbol, recipient=self.operator_address, base_units=token_balance
                )
                self.log.write(
                    "payer_token_returned", symbol=symbol, base_units=token_balance, transaction=transaction_hash
                )
        balance = await self.chain.read_native_balance(self.payer.address)
        if balance:
            transaction = await self.chain.prepare_transaction(
                self.payer, destination=self.operator_address, amount_wei=0
            )
            remaining = balance - transaction["gas"] * transaction["maxFeePerGas"]
            if remaining > 0:
                transaction["value"] = remaining
                transaction["nonce"] = await self.chain.read_pending_nonce(self.payer.address)
                transaction_hash = await self.chain.broadcast_until_mined(self.payer, transaction=transaction)
                self.log.write("payer_native_returned", transaction=transaction_hash)

    async def wait_for_paid_and_settled_invoices(self, invoices: list[dict]) -> None:
        deadline = time.monotonic() + PAY_THROUGH_TIMEOUT_SECONDS
        last_statuses: dict[str, str] = {}
        while time.monotonic() < deadline:
            complete = True
            for invoice in invoices:
                view = await self.gateway.read_public_invoice(invoice["id"])
                status = view["status"]
                if last_statuses.get(invoice["id"]) != status:
                    self.log.write("invoice_status", invoice=invoice["id"], status=status)
                    last_statuses[invoice["id"]] = status
                self.checks.require(
                    status not in {"expired", "cancelled"}, message=f"on-time live payment closed as {status}"
                )
                if status not in {"paid", "overpaid"}:
                    complete = False
                    continue
                if not any(sweep["status"] == "final" for sweep in view["sweeps"]):
                    complete = False
                if invoice.get("expect_refund") and not any(refund["status"] == "final" for refund in view["refunds"]):
                    complete = False
            if complete:
                return
            await asyncio.sleep(10)
        raise RuntimeError("Arbitrum live payments or outgoing operations did not finalize within one hour")

    async def verify_final_invoices(self, invoices: list[dict]) -> None:
        for invoice in invoices:
            final_view = await self.gateway.read_public_invoice(invoice["id"])
            self.checks.require(final_view["chain"]["id"] == CHAIN_KEY, message="payment settled on the wrong network")
            if invoice.get("expect_refund"):
                refunds = [refund for refund in final_view["refunds"] if refund["status"] == "final"]
                self.checks.require(
                    any(
                        refund["to_address"] == self.payer.address and Decimal(refund["amount"]) >= Decimal("1.49")
                        for refund in refunds
                    ),
                    message="overpay refund amount or recipient differs",
                )
            self.log.write(
                "scenario_passed", invoice=invoice["id"], chain=final_view["chain"]["id"], status=final_view["status"]
            )


if __name__ == "__main__":
    flow = ArbitrumLiveFlow(ArbitrumLiveSettings())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-invoices", nargs="+", metavar="INVOICE_ID", default=[])
    parser.add_argument("--refund-invoice", metavar="INVOICE_ID")
    options = parser.parse_args()
    sys.exit(
        uvloop.run(flow.run(resumed_invoice_ids=options.resume_invoices, refund_invoice_id=options.refund_invoice))
    )
