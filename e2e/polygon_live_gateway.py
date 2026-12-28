"""Production's API and operator CLI, as the live Polygon run uses them."""

import asyncio
from collections.abc import Callable
import sys
import time

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
import httpx
from live_flow_settings import PolygonLiveSettings
from polygon_live_accounts import PolygonLiveAccounts
from polygon_live_operator import CHAIN_KEY

API_URL = "http://api:8000/api/v1"


class PolygonLiveGateway:
    """Invoices of the throwaway account, of the operator's account and as their payers see them. An invoice is the plain
    object the API sent."""

    def __init__(
        self, settings: PolygonLiveSettings, *, accounts: PolygonLiveAccounts, http_client: httpx.AsyncClient
    ) -> None:
        self.settings = settings
        self.accounts = accounts
        self.http_client = http_client
        self.checks = FlowChecks()
        # The account routes take only the passkey session cookie, and a change needs the public origin as Origin.
        self.account_headers = {
            "Cookie": f"__Host-pay_account_session={settings.account_session_token.get_secret_value()}",
            "Origin": settings.public_base_url.rstrip("/"),
        }
        self.operator_account_headers = {"Authorization": f"Bearer {settings.operator_api_token.get_secret_value()}"}
        # Invoices made with the operator account's token: read with it too, since the throwaway account cannot see them.
        self.operator_account_invoice_ids: set[str] = set()

    async def post_invoice_waiting_out_rate_limit(
        self, request_body: dict, *, headers: dict[str, str]
    ) -> httpx.Response:
        """``POST /invoices``, waiting out a 429's ``Retry-After``: account invoice creation shares the per-network
        budget of 10 writes a minute (app/rate_limit_middleware.py), which bad_input_never_errors_500 spends on its
        own."""
        for _ in range(3):
            reply = await self.http_client.post(f"{API_URL}/invoices", headers=headers, json=request_body)
            if reply.status_code != 429:
                return reply
            await asyncio.sleep(int(reply.headers.get("Retry-After", "60")) + 1)
        return reply

    async def create_invoice(self, request_body: dict, *, refundable: bool) -> dict:
        """``refundable``: made by the operator's account with its API token and paying its own payout address, so the
        float refunds on it; without the token those scenarios are left out up front (``needs_operator_account``)."""
        if refundable:
            request_body = {**request_body, "destination_address": self.settings.refundable_destination}
        reply = await self.post_invoice_waiting_out_rate_limit(
            request_body, headers=self.operator_account_headers if refundable else self.account_headers
        )
        self.checks.require(reply.status_code == 201, message=f"create invoice: {reply.status_code} {reply.text}")
        invoice = reply.json()
        if refundable:
            self.operator_account_invoice_ids.add(invoice["id"])
        return invoice

    async def create_pol_invoice(self, amount: str, *, note: str, refundable: bool = False, **fields: object) -> dict:
        request_body = {"price": {"amount": amount, "currency": "POL"}, "accepted_assets": {CHAIN_KEY: ["POL"]},
                        "note": note, "destination_address": self.accounts.operator.address, **fields}  # fmt: skip
        return await self.create_invoice(request_body, refundable=refundable)

    async def create_token_invoice(self, amount: str, *, symbol: str, note: str, refundable: bool = False) -> dict:
        request_body = {"price": {"amount": amount, "currency": symbol}, "accepted_assets": {CHAIN_KEY: [symbol]},
                        "note": note, "destination_address": self.accounts.operator.address}  # fmt: skip
        return await self.create_invoice(request_body, refundable=refundable)

    async def read_invoice(self, invoice_id: str) -> dict:
        headers = (
            self.operator_account_headers if invoice_id in self.operator_account_invoice_ids else self.account_headers
        )
        reply = await self.http_client.get(f"{API_URL}/invoices/{invoice_id}", headers=headers)
        self.checks.require(reply.status_code == 200, message=f"read invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def wait_for_invoice(
        self, invoice_id: str, *, description: str, condition: Callable[[dict], bool], timeout_seconds: float = 240
    ) -> dict:
        deadline = time.monotonic() + timeout_seconds
        while not condition(invoice := await self.read_invoice(invoice_id)):
            self.checks.require(
                time.monotonic() < deadline,
                message=f"{invoice_id}: no {description} in {timeout_seconds:.0f} s (status {invoice['status']})",
            )
            await asyncio.sleep(2)
        return invoice

    async def wait_until_paid_and_swept(self, invoice_id: str) -> dict:
        return await self.wait_for_invoice(invoice_id, description="paid and swept", condition=self.is_paid_and_swept)

    async def wait_until_overpaid_and_refunded(self, invoice_id: str) -> dict:
        return await self.wait_for_invoice(
            invoice_id, description="overpaid, swept and refunded",
            condition=lambda current: current["status"] == "overpaid" and self.is_swept_final(current)
            and bool(current["refunds"]) and current["refunds"][-1]["status"] == "final",
        )  # fmt: skip

    def is_swept_final(self, invoice: dict) -> bool:
        return bool(invoice["sweeps"]) and all(sweep["status"] == "final" for sweep in invoice["sweeps"])

    def is_paid_and_swept(self, invoice: dict) -> bool:
        return invoice["status"] == "paid" and self.is_swept_final(invoice)

    async def request_signed_refund(self, invoice_id: str, *, signer: LocalAccount) -> httpx.Response:
        """Ask for the payer's offer and sign it with ``signer`` (the payer, or someone pretending to be)."""
        invoice_url = f"{API_URL}/public/invoices/{invoice_id}"
        offers = (await self.http_client.post(f"{invoice_url}/refund-offers")).json()["items"]
        offer = next(item for item in offers if item["to_address"] == self.accounts.payer.address)
        signature = Account.sign_message(encode_defunct(text=offer["message"]), private_key=signer.key).signature
        request_body = {"nonce": offer["nonce"], "signature": "0x" + signature.hex().removeprefix("0x")}
        return await self.http_client.post(f"{invoice_url}/refund-requests", json=request_body)

    async def read_public_invoice(self, invoice_id: str) -> dict:
        reply = await self.http_client.get(f"{API_URL}/public/invoices/{invoice_id}")
        self.checks.require(reply.status_code == 200, message=f"read invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def run_operator_cli(self, *arguments: str) -> tuple[int, str]:
        """(exit code, the end of its output). It runs where this process does and gets its whole environment, quieter
        logs on top (through ``env``)."""
        process = await asyncio.create_subprocess_exec(
            "env", "LOG_LEVEL=WARNING", sys.executable, "-m", "app.cli", *arguments,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        try:
            output, error_output = await process.communicate()
        finally:
            if process.returncode is None:  # interrupted: not left behind
                process.kill()
                await process.wait()
        return await process.wait(), (output.decode() + error_output.decode()).strip()[-600:]
