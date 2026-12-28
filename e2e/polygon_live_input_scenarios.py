"""Hostile input to production's API, on the live Polygon run."""

import asyncio

from polygon_live_gateway import API_URL
from polygon_live_operator import CHAIN_KEY
from polygon_live_run import PolygonLiveRun


class PolygonLiveInputScenarios:
    """Requests the API must refuse. Nothing is paid."""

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
