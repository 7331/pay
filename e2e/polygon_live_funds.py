"""The operator's float on live Polygon: what a run may take from it, lends the payers and gives back."""

from collections.abc import Sequence
from decimal import Decimal
from unittest import SkipTest

from live_flow_log import LiveFlowLog
from polygon_live_accounts import PolygonLiveAccounts
from polygon_live_chain import NATIVE_TRANSFER_GAS, TOKEN_ADDRESSES, TOKEN_DECIMALS, WEI_PER_POL, PolygonLiveChain
from polygon_live_operator import PolygonLiveOperator
from polygon_live_scenario import PolygonLiveScenario


class PolygonLiveFunds:
    """Funds the payer before the scenarios and returns both payers' leftovers after them."""

    def __init__(
        self,
        accounts: PolygonLiveAccounts,
        *,
        chain: PolygonLiveChain,
        operator: PolygonLiveOperator,
        minimum_refund_usd: Decimal,
        log: LiveFlowLog,
    ) -> None:
        self.accounts = accounts
        self.chain = chain
        self.operator = operator
        self.minimum_refund_usd = minimum_refund_usd
        self.log = log

    async def find_token_shortfalls(self, scenarios: Sequence[PolygonLiveScenario]) -> list[str]:
        """What the operator's token float lacks for the chosen scenarios: the payer's funding up front plus what the
        float itself pays out (a refund). The float is only the refund key's top-up target (chains.toml), so a
        run must not start and then fail at a funding transfer the float cannot cover."""
        needed_units: dict[str, int] = {}
        scenarios_by_symbol: dict[str, list[str]] = {}
        for scenario in scenarios:
            for symbol, amount_text in [*scenario.payer_tokens.items(), *scenario.float_payout_tokens.items()]:
                needed_units[symbol] = needed_units.get(symbol, 0) + self.chain.to_token_units(amount_text)
                scenarios_by_symbol.setdefault(symbol, []).append(scenario.name)
        shortfalls = []
        for symbol, units in needed_units.items():
            held_units = await self.chain.read_token_balance(self.accounts.operator.address, symbol=symbol)
            if held_units < units:
                scenario_names = ", ".join(dict.fromkeys(scenarios_by_symbol[symbol]))
                shortfalls.append(f"{symbol}: needs {Decimal(units).scaleb(-TOKEN_DECIMALS)}, the operator holds "
                                  f"{Decimal(held_units).scaleb(-TOKEN_DECIMALS)} (for {scenario_names})")  # fmt: skip
        return shortfalls

    async def require_refund_cover(self, excess_pol: Decimal) -> None:
        """Skip when the excess would be under the minimum refund or the float cannot pay it."""
        if not await self.is_refund_due(excess_pol):
            raise SkipTest(f"{excess_pol} POL is under the {self.minimum_refund_usd} USD minimum refund")
        operator_balance = await self.chain.read_native_balance(self.accounts.operator.address)
        if operator_balance < self.chain.to_wei(str(excess_pol)) + self.chain.to_wei("0.5"):
            raise SkipTest(f"the float cannot pay a {excess_pol} POL refund")

    async def is_refund_due(self, excess_pol: Decimal) -> bool:
        return excess_pol * await self.chain.read_pol_price_usd() >= self.minimum_refund_usd

    async def fund_payer(self, scenarios: Sequence[PolygonLiveScenario], *, operator_balance: int) -> None:
        """POL and tokens for every chosen scenario, one named twice counted twice. The operator keeps 0.5 POL."""
        payer = self.accounts.payer
        # 0.1 for the POL leftover's return, 0.1 more when tokens go back too.
        payer_funding_pol = sum((scenario.payer_pol for scenario in scenarios), Decimal("0.1"))
        payer_funding_pol += Decimal("0.1") if any(scenario.payer_tokens for scenario in scenarios) else 0
        payer_funding_pol = min(payer_funding_pol, Decimal(operator_balance - self.chain.to_wei("0.5")) / WEI_PER_POL)
        funding_hash = await self.operator.send(
            to=payer.address, value_wei=self.chain.to_wei(str(payer_funding_pol.quantize(Decimal("0.0001"))))
        )
        self.log.write("payer_funded", payer=payer.address, pol=payer_funding_pol, transaction=funding_hash)
        token_funding: dict[str, Decimal] = {}
        for scenario in scenarios:
            for symbol, amount_text in scenario.payer_tokens.items():
                token_funding[symbol] = token_funding.get(symbol, Decimal(0)) + Decimal(amount_text)
        for symbol, amount in token_funding.items():
            token_hash = await self.send_operator_token(symbol, base_units=self.chain.to_token_units(str(amount)))
            self.log.write("payer_funded", payer=payer.address, token=symbol, amount=amount, transaction=token_hash)

    async def send_operator_token(self, symbol: str, *, base_units: int) -> str:
        """From the float to the payer."""
        return await self.operator.send(
            to=TOKEN_ADDRESSES[symbol], value_wei=0,
            call_data=self.chain.build_token_transfer(self.accounts.payer.address, base_units=base_units),
        )  # fmt: skip

    async def return_leftovers(self) -> None:
        """Tokens, then POL, from both derived payers back to the operator; each endpoint's answer is logged. Balances
        are read at the newest block this run's own receipts reached: right after a payment, a lagging endpoint's
        `latest` still showed the paid tokens (the return reverted) and the POL before the payment's gas (every endpoint
        answered the return with an error), 2026-10-15. An endpoint without that block errors, so `call_rpc` asks the
        next."""
        operator_address = self.accounts.operator.address
        balance_block_tag = self.read_newest_block_tag()
        for account in [self.accounts.second_payer, self.accounts.payer]:
            for symbol in TOKEN_ADDRESSES:
                token_units = await self.chain.read_token_balance(
                    account.address, symbol=symbol, block_tag=balance_block_tag
                )
                if token_units and await self.chain.read_native_balance(account.address):
                    token_hash = await self.chain.send_token(
                        account, symbol=symbol, to=operator_address, base_units=token_units
                    )
                    self.log.write("leftover_returned", account=account.address, token=symbol,
                                   amount=Decimal(token_units).scaleb(-TOKEN_DECIMALS), transaction=token_hash)  # fmt: skip
            _, maximum_fee, tip = await self.chain.read_fees()
            # 0.01 POL kept back: a lagging read can still show the balance before the token returns' gas. The key is
            # derived, so the next run returns it.
            balance = await self.chain.read_native_balance(account.address, block_tag=self.read_newest_block_tag())
            if (leftover_wei := balance - NATIVE_TRANSFER_GAS * maximum_fee - self.chain.to_wei("0.01")) <= 0:
                continue
            raw_transaction, leftover_hash = self.chain.sign_transaction(
                account, nonce=await self.chain.read_next_nonce(account.address), to=operator_address,
                value_wei=leftover_wei, maximum_fee=maximum_fee, tip=tip, gas=NATIVE_TRANSFER_GAS,
            )  # fmt: skip
            answers = await self.chain.broadcast_to_every_rpc(raw_transaction)
            self.log.write("leftover_broadcast", account=account.address, transaction=leftover_hash, answers=answers)
            await self.chain.wait_for_receipt(leftover_hash)
            self.log.write("leftover_returned", account=account.address, pol=leftover_wei / WEI_PER_POL,
                           transaction=leftover_hash)  # fmt: skip

    def read_newest_block_tag(self) -> str:
        return hex(self.chain.newest_receipt_block) if self.chain.newest_receipt_block else "latest"
