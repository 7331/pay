"""USDC and USDT payments on live Polygon."""

from unittest import SkipTest

from polygon_live_run import PolygonLiveRun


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
        invoice = await self.gateway.create_token_invoice("1", symbol="USDC", note="live e2e: USDC paid exactly")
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
        invoice = await self.gateway.create_token_invoice(
            "1", symbol="USDT", note="live e2e: USDT underpaid then topped up"
        )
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
        invoice = await self.gateway.create_token_invoice(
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
