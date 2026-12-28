"""Production's API, as the live Arbitrum run uses it."""

import asyncio

from arbitrum_live_operator import CHAIN_KEY
from flow_checks import FlowChecks
import httpx
from live_flow_settings import ArbitrumLiveSettings

API_URL = "http://api:8000/api/v1"


class ArbitrumLiveGateway:
    """Requests as the throwaway account unless told otherwise. An answer is the plain object the API sent."""

    def __init__(self, settings: ArbitrumLiveSettings, *, http_client: httpx.AsyncClient) -> None:
        self.http_client = http_client
        self.checks = FlowChecks()
        self.account_headers = {
            "Cookie": f"__Host-pay_account_session={settings.account_session_token.get_secret_value()}",
            "Origin": settings.public_base_url.rstrip("/"),
        }
        self.operator_account_headers = {"Authorization": f"Bearer {settings.operator_api_token.get_secret_value()}"}

    async def request(
        self,
        method: str,
        *,
        path: str,
        body: dict | None = None,
        expected_status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> dict:
        """A read is asked up to six times while the API is unreachable or answers a 5xx; a write is sent once."""
        attempts_left = 6 if method == "GET" else 1
        while True:
            attempts_left -= 1
            try:
                response = await self.http_client.request(
                    method, API_URL + path, headers=headers or self.account_headers, json=body
                )
            except httpx.TransportError:
                if attempts_left == 0:
                    raise
            else:
                if response.status_code < 500 or attempts_left == 0:
                    self.checks.require(
                        response.status_code == expected_status,
                        message=f"gateway {method} {path} returned {response.status_code}",
                    )
                    return response.json()
            await asyncio.sleep(2)

    async def read_public_invoice(self, invoice_id: str) -> dict:
        return await self.request("GET", path=f"/public/invoices/{invoice_id}")

    async def create_chosen_invoice(
        self, *, symbol: str, destination: str, note: str, by_operator_account: bool = False
    ) -> dict:
        """A 1 USD invoice on both networks, picked on Arbitrum. ``by_operator_account``: made with the operator
        account's API token (``POST /invoices``) rather than signed out, so the float refunds on it."""
        invoice = await self.request(
            "POST",
            path="/invoices" if by_operator_account else "/public/invoices",
            expected_status=201,
            body={
                "price": {"amount": "1", "currency": "USD"},
                "accepted_assets": {"polygon": ["USDC"] if symbol == "ETH" else [symbol], CHAIN_KEY: [symbol]},
                "destination_address": destination,
                "note": note,
            },
            headers=self.operator_account_headers if by_operator_account else None,
        )
        self.checks.require(
            invoice["status"] == "awaiting_asset" and invoice["deposit_address"] is None,
            message="mixed invoice exposed a deposit before the network choice",
        )
        self.checks.require(invoice["chain"] is None, message="mixed invoice names a network before the choice")
        options = invoice["payment_options"]
        self.checks.require(
            any(option["chain"]["id"] == CHAIN_KEY and option["asset"]["symbol"] == symbol for option in options),
            message="invoice offers no requested Arbitrum coin",
        )
        return await self.request(
            "POST",
            path=f"/public/invoices/{invoice['id']}/payment-option",
            body={"chain_id": CHAIN_KEY, "asset_symbol": symbol},
        )
