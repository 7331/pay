"""Paying an existing invoice by hand on live Polygon (2026-10-15)."""

from decimal import Decimal
import re

from polygon_live_chain import TOKEN_ADDRESSES, TOKEN_DECIMALS, WEI_PER_POL
from polygon_live_gateway import API_URL
from polygon_live_operator import CHAIN_KEY
from polygon_live_run import PolygonLiveRun

# Open to a payment that counts: a paid, expired or cancelled invoice would only take a late payment.
PAYABLE_INVOICE_STATUSES = ("awaiting_asset", "awaiting_payment", "confirming", "underpaid")
NATIVE_SYMBOL = "POL"
# POL for the payer's gas beyond what it sends: a token transfer, the leftovers' return, and a margin (as the token
# scenarios budget it).
PAY_INVOICE_GAS_FUNDING_POL = Decimal("0.3")
# What the operator keeps after funding the payer, as the scenario runs keep it.
OPERATOR_POL_RESERVE = Decimal("0.5")


class PolygonLiveInvoicePayment:
    """``pay_invoice <invoice id> <amount> [symbol]``. The operator nonce rules hold as for the scenarios: crashed runs'
    nonces are filled first and every operator send takes its nonce from the allocator. No in-flight check: the
    watcher's operations take their nonces from the same allocator, and this command measures no run cost."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.live = live
        self.checks = live.checks
        self.log = live.log
        self.chain = live.chain
        self.operator = live.accounts.operator
        self.payer = live.accounts.payer

    async def run(self, arguments: list[str]) -> int:
        """The process's exit code."""
        if len(arguments) not in {2, 3}:
            self.log.print_refusal("usage: pay_invoice <invoice id> <amount> [symbol, default USDC]")
            return 2
        invoice_id, amount_text, *symbol_argument = arguments
        if not re.fullmatch(r"\d+(\.\d+)?", amount_text):
            self.log.print_refusal(f"{amount_text}: the amount is a plain decimal, e.g. 0.50")
            return 2
        refusal = await self.live.operator.prepare_nonces()
        if refusal is not None:
            self.log.print_refusal(f"{refusal}; not starting")
            return 2
        symbol = (symbol_argument or ["USDC"])[0].upper()
        try:
            result = await self.pay_invoice(invoice_id, amount_text=amount_text, symbol=symbol)
        except AssertionError as error:
            self.log.write("pay_invoice", outcome="failed", error=str(error))
            return 1
        finally:
            await self.live.funds.return_leftovers()
        self.log.print_result(result, is_indented=False)
        return 0

    async def pay_invoice(self, invoice_id: str, *, amount_text: str, symbol: str) -> dict[str, object]:
        """Pays ``amount_text`` of ``symbol`` to the invoice's deposit from the derived payer, funded from the float for
        this payment and its gas. Waits only until the payment is mined: the watcher credits it once final."""
        self.checks.require(
            symbol == NATIVE_SYMBOL or symbol in TOKEN_ADDRESSES,
            message=f"{symbol}: pay_invoice pays {NATIVE_SYMBOL} or {', '.join(TOKEN_ADDRESSES)}",
        )
        invoice = await self.live.gateway.read_public_invoice(invoice_id)
        self.checks.require(
            invoice["status"] in PAYABLE_INVOICE_STATUSES,
            message=f"{invoice_id} is {invoice['status']}: not open to a payment",
        )
        invoice = await self.choose_coin(invoice, symbol=symbol)
        asset = invoice["asset"]
        self.checks.require(
            (asset["token_address"] or "").lower() == TOKEN_ADDRESSES.get(symbol, "").lower(),
            message=f"{symbol}'s token address on the invoice is {asset['token_address']}, not the one this script sends",
        )
        base_units = self.to_base_units_exactly(amount_text, decimals=int(asset["decimals"]))
        payer_pol_funding = PAY_INVOICE_GAS_FUNDING_POL + (Decimal(amount_text) if symbol == NATIVE_SYMBOL else 0)
        await self.require_float_cover(payer_pol_funding, symbol=symbol, base_units=base_units, amount_text=amount_text)
        payment_hash = await self.fund_payer_and_pay(
            invoice["deposit_address"], symbol=symbol, base_units=base_units, amount_text=amount_text,
            payer_pol_funding=payer_pol_funding,
        )  # fmt: skip
        self.log.write("invoice_paid", invoice=invoice_id, symbol=symbol, amount=amount_text, transaction=payment_hash)
        return {"invoice": invoice_id, "symbol": symbol, "amount": amount_text, "transaction": payment_hash,
                "deposit_address": invoice["deposit_address"]}  # fmt: skip

    async def choose_coin(self, invoice: dict, *, symbol: str) -> dict:
        """The invoice with ``symbol`` on this chain as its coin: picked through ``POST
        /public/invoices/{id}/payment-option`` as the payer page does while the invoice waits for a pick; refused when it
        already asks another coin."""
        if invoice["status"] == "awaiting_asset":
            offered_pairs = {
                (option["chain"]["id"], option["asset"]["symbol"]) for option in invoice["payment_options"]
            }
            self.checks.require(
                (CHAIN_KEY, symbol) in offered_pairs,
                message=f"{invoice['id']} does not offer {symbol} on {CHAIN_KEY}: {sorted(offered_pairs)}",
            )
            reply = await self.live.http_client.post(
                f"{API_URL}/public/invoices/{invoice['id']}/payment-option",
                json={"asset_symbol": symbol, "chain_id": CHAIN_KEY},
            )
            self.checks.require(reply.status_code == 200, message=f"pick {symbol}: {reply.status_code} {reply.text}")
            invoice = reply.json()
        asked_pair = (invoice["chain"]["id"], (invoice["asset"] or {}).get("symbol"))
        self.checks.require(
            asked_pair == (CHAIN_KEY, symbol),
            message=f"{invoice['id']} asks {asked_pair[1]} on {asked_pair[0]}, not {symbol}",
        )
        self.checks.require(bool(invoice["deposit_address"]), message=f"{invoice['id']} has no deposit address")
        return invoice

    def to_base_units_exactly(self, amount_text: str, *, decimals: int) -> int:
        """Refuses an amount the coin cannot hold exactly, so nothing is rounded silently."""
        base_units = Decimal(amount_text).scaleb(decimals)
        self.checks.require(
            base_units > 0 and base_units == base_units.to_integral_value(),
            message=f"{amount_text} is not a positive amount with at most {decimals} decimals",
        )
        return int(base_units)

    async def require_float_cover(
        self, payer_pol_funding: Decimal, *, symbol: str, base_units: int, amount_text: str
    ) -> None:
        operator_pol = Decimal(await self.chain.read_native_balance(self.operator.address)) / WEI_PER_POL
        self.checks.require(
            operator_pol >= payer_pol_funding + OPERATOR_POL_RESERVE,
            message=f"the float holds {operator_pol} POL; the payment needs {payer_pol_funding} plus a "
            f"{OPERATOR_POL_RESERVE} reserve",
        )
        if symbol != NATIVE_SYMBOL:
            operator_token_units = await self.chain.read_token_balance(self.operator.address, symbol=symbol)
            self.checks.require(
                operator_token_units >= base_units,
                message=f"the float holds {Decimal(operator_token_units).scaleb(-TOKEN_DECIMALS)} {symbol}, "
                f"short of {amount_text}",
            )

    async def fund_payer_and_pay(
        self, deposit_address: str, *, symbol: str, base_units: int, amount_text: str, payer_pol_funding: Decimal
    ) -> str:
        funding_hash = await self.live.operator.send(
            to=self.payer.address, value_wei=self.chain.to_wei(str(payer_pol_funding))
        )
        self.log.write("payer_funded", payer=self.payer.address, pol=payer_pol_funding, transaction=funding_hash)
        if symbol == NATIVE_SYMBOL:
            return await self.chain.send_native(self.payer, to=deposit_address, value_wei=base_units)
        token_hash = await self.live.funds.send_operator_token(symbol, base_units=base_units)
        self.log.write(
            "payer_funded", payer=self.payer.address, token=symbol, amount=amount_text, transaction=token_hash
        )
        return await self.chain.send_token(self.payer, symbol=symbol, to=deposit_address, base_units=base_units)
