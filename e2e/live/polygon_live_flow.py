"""End-to-end run on live Polygon mainnet against the production stack, with real money, by hand:

    e2e/live/run_live_flow.sh [scenario ...]        # all scenarios when none is named
    e2e/live/run_live_flow.sh return_leftovers      # only send the payers' leftovers back
    e2e/live/run_live_flow.sh settle_abandoned_refund <invoice id> <operation id> <nonce-taking hash>
                                               # finish an abandoned-refund run stopped after its race
    e2e/live/run_live_flow.sh pay_invoice <invoice id> <amount> [symbol]
                                               # pay an existing invoice <amount> USDC (or USDT, POL) from a payer the
                                               # float funds; run it twice for an underpay then a top-up

Invoices name the operator as their destination, so swept money returns to the float and a run costs gas only; the
refund scenarios pay `PAY_DEFAULT_DESTINATION_ADDRESS`, so their amounts move to the owner's payout wallet. A scenario
that needs more POL than the operator holds, or an operator account's token that is not set, is skipped and says so.
"""

import asyncio
from decimal import Decimal
import re
import sys
import time
from unittest import SkipTest

from live.live_flow import PolygonLiveSettings, has_secret_value
from live.polygon_live_run import PolygonLiveRun, PolygonLiveScenario
from live.polygon_live_scenarios import (
    PolygonLiveInputScenarios,
    PolygonLivePaymentScenarios,
    PolygonLiveRefundScenarios,
    PolygonLiveTokenScenarios,
)
from stack.flow_checks import require
import uvloop


class PolygonLiveInvoicePayment:
    """``pay_invoice <invoice id> <amount> [symbol]``. The operator nonce rules hold as for the scenarios: crashed runs'
    nonces are filled first and every operator send takes its nonce from the allocator. No in-flight check: the
    watcher's operations take their nonces from the same allocator, and this command measures no run cost."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.live = live
        self.log = live.log
        self.chain = live.chain
        self.operator = live.accounts.operator
        self.payer = live.accounts.payer

    async def run(self, arguments: list[str]) -> int:
        """The process's exit code."""
        match arguments:
            case [invoice_id, amount_text]:
                symbol = "USDC"
            case [invoice_id, amount_text, symbol_argument]:
                symbol = symbol_argument.upper()
            case _:
                self.log.print_error("usage: pay_invoice <invoice id> <amount> [symbol, default USDC]")
                return 2
        if not re.fullmatch(r"\d+(\.\d+)?", amount_text):
            self.log.print_error(f"{amount_text}: the amount is a plain decimal, e.g. 0.50")
            return 2
        if (nonce_problem := await self.live.operator.prepare_nonces()) is not None:
            self.log.print_error(f"{nonce_problem}; not starting")
            return 2
        try:
            result = await self.pay_invoice(invoice_id, amount_text=amount_text, symbol=symbol)
        except AssertionError as error:
            self.log.write("pay_invoice", outcome="failed", error=str(error))
            return 1
        finally:
            await self.live.funds.return_leftovers()
        self.log.print_result(result, is_indented=False)
        return 0

    async def pay_invoice(
        self,
        invoice_id: str,
        *,
        amount_text: str,
        symbol: str,
        # POL for the payer's gas beyond what it sends: a token transfer, the leftovers' return, and a margin (as the token
        # scenarios budget it).
        pay_invoice_gas_funding_pol: Decimal = Decimal("0.3"),
    ) -> dict[str, object]:
        """Pays ``amount_text`` of ``symbol`` to the invoice's deposit from the derived payer, funded from the float for
        this payment and its gas. Waits only until the payment is mined: the watcher credits it once final."""
        require(
            symbol == "POL" or symbol in self.chain.token_addresses,
            message=f"{symbol}: pay_invoice pays POL or {', '.join(self.chain.token_addresses)}",
        )
        invoice = await self.live.gateway.read_public_invoice(invoice_id)
        # Open to a payment that counts: a paid, expired or cancelled invoice would only take a late payment.
        require(
            invoice["status"] in {"awaiting_asset", "awaiting_payment", "confirming", "underpaid"},
            message=f"{invoice_id} is {invoice['status']}: not open to a payment",
        )
        invoice = await self.choose_coin(invoice, symbol=symbol)
        asset = invoice["asset"]
        match asset["token_address"]:
            case None:
                is_sent_coin = symbol == "POL"
            case token_address:
                is_sent_coin = symbol != "POL" and token_address.lower() == self.chain.token_addresses[symbol].lower()
        require(
            is_sent_coin,
            message=f"{symbol}'s token address on the invoice is {asset['token_address']}, not the one this script sends",
        )
        base_units = self.to_base_units_exactly(amount_text, decimals=int(asset["decimals"]))
        payer_pol_funding = pay_invoice_gas_funding_pol + (Decimal(amount_text) if symbol == "POL" else 0)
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
        /public/invoices/{id}/payment-option`` as the payer page does while the invoice waits for a pick; an error when
        it already asks another coin."""
        if invoice["status"] == "awaiting_asset":
            offered_pairs = {
                (option["chain"]["id"], option["asset"]["symbol"]) for option in invoice["payment_options"]
            }
            require(
                (self.chain.chain_key, symbol) in offered_pairs,
                message=f"{invoice['id']} does not offer {symbol} on {self.chain.chain_key}: {sorted(offered_pairs)}",
            )
            reply = await self.live.http_client.post(
                f"{self.live.gateway.api_url}/public/invoices/{invoice['id']}/payment-option",
                json={"asset_symbol": symbol, "chain_id": self.chain.chain_key},
            )
            require(reply.status_code == 200, message=f"pick {symbol}: {reply.status_code} {reply.text}")
            invoice = reply.json()
        asked_pair = (invoice["chain"]["id"], invoice["asset"]["symbol"])
        require(
            asked_pair == (self.chain.chain_key, symbol),
            message=f"{invoice['id']} asks {asked_pair[1]} on {asked_pair[0]}, not {symbol}",
        )
        require(bool(invoice["deposit_address"]), message=f"{invoice['id']} has no deposit address")
        return invoice

    def to_base_units_exactly(self, amount_text: str, *, decimals: int) -> int:
        """Raises on an amount the coin cannot hold exactly, so nothing is rounded silently."""
        base_units = Decimal(amount_text).scaleb(decimals)
        require(
            base_units > 0 and base_units == base_units.to_integral_value(),
            message=f"{amount_text} is not a positive amount with at most {decimals} decimals",
        )
        return int(base_units)

    async def require_float_cover(
        self,
        payer_pol_funding: Decimal,
        *,
        symbol: str,
        base_units: int,
        amount_text: str,
        # What the operator keeps after funding the payer, as the scenario runs keep it.
        operator_pol_reserve: Decimal = Decimal("0.5"),
    ) -> None:
        operator_pol = Decimal(await self.chain.read_native_balance(self.operator.address)) / 10**18
        require(
            operator_pol >= payer_pol_funding + operator_pol_reserve,
            message=f"the float holds {operator_pol} POL; the payment needs {payer_pol_funding} plus a "
            f"{operator_pol_reserve} reserve",
        )
        if symbol != "POL":
            operator_token_units = await self.chain.read_token_balance(self.operator.address, symbol=symbol)
            require(
                operator_token_units >= base_units,
                message=f"the float holds {Decimal(operator_token_units).scaleb(-self.chain.token_decimals)} {symbol}, "
                f"short of {amount_text}",
            )

    async def fund_payer_and_pay(
        self, deposit_address: str, *, symbol: str, base_units: int, amount_text: str, payer_pol_funding: Decimal
    ) -> str:
        funding_hash = await self.live.operator.send(
            to=self.payer.address, value_wei=self.chain.to_wei(str(payer_pol_funding))
        )
        self.log.write("payer_funded", payer=self.payer.address, pol=payer_pol_funding, transaction=funding_hash)
        if symbol == "POL":
            return await self.chain.send(self.payer, to=deposit_address, value_wei=base_units)
        token_hash = await self.live.funds.send_operator_token(symbol, base_units=base_units)
        self.log.write(
            "payer_funded", payer=self.payer.address, token=symbol, amount=amount_text, transaction=token_hash
        )
        return await self.chain.send_token(self.payer, symbol=symbol, to=deposit_address, base_units=base_units)


class PolygonLiveFlow:
    """The commands above. Whatever ends the scenarios or a payment, Ctrl-C included, the payers' leftovers go back and
    then the throwaway account is deleted. What a funding that failed halfway left with the payer waits for the next
    run."""

    def __init__(self, live: PolygonLiveRun) -> None:
        self.live = live
        self.log = live.log
        self.payments = PolygonLivePaymentScenarios(live)
        self.refunds = PolygonLiveRefundScenarios(live)
        self.inputs = PolygonLiveInputScenarios(live)
        self.tokens = PolygonLiveTokenScenarios(live)

    def list_scenarios(self) -> list[PolygonLiveScenario]:
        """In the order they run when none is named."""
        return [
            PolygonLiveScenario(name="speed_up", run=self.payments.scenario_speed_up, payer_pol=Decimal("0.65")),
            PolygonLiveScenario(
                name="cancel_then_pay", run=self.payments.scenario_cancel_then_pay, payer_pol=Decimal("0.65")
            ),
            PolygonLiveScenario(
                name="late_payment_swept", run=self.payments.scenario_late_payment_swept, payer_pol=Decimal("1.25")
            ),
            PolygonLiveScenario(
                name="dust_on_a_closed_deposit_is_not_swept",
                run=self.payments.scenario_dust_on_a_closed_deposit_is_not_swept,
                payer_pol=Decimal("0.65"),
            ),
            PolygonLiveScenario(
                name="overpaid_refund_attempt_abandoned",
                run=self.refunds.scenario_overpaid_refund_attempt_abandoned,
                payer_pol=Decimal("11.15"),
                needs_operator_account=True,
            ),
            PolygonLiveScenario(
                name="two_senders_split_one_invoice",
                run=self.payments.scenario_two_senders_split_one_invoice,
                payer_pol=Decimal("0.7"),
            ),
            PolygonLiveScenario(
                name="one_contract_call_pays_two_invoices",
                run=self.payments.scenario_one_contract_call_pays_two_invoices,
                payer_pol=Decimal("1.3"),
            ),
            PolygonLiveScenario(
                name="accuracy_boundary_then_accept_partial",
                run=self.payments.scenario_accuracy_boundary_then_accept_partial,
                payer_pol=Decimal("1.25"),
            ),
            PolygonLiveScenario(
                name="cancel_while_a_payment_is_in_flight",
                run=self.payments.scenario_cancel_while_a_payment_is_in_flight,
                payer_pol=Decimal("0.65"),
            ),
            PolygonLiveScenario(
                name="bad_input_never_errors_500",
                run=self.inputs.scenario_bad_input_never_errors_500,
                payer_pol=Decimal(0),
            ),
            PolygonLiveScenario(
                name="sweep_survives_a_watcher_crash",
                run=self.payments.scenario_sweep_survives_a_watcher_crash,
                payer_pol=Decimal("0.65"),
            ),
            PolygonLiveScenario(
                name="three_inputs_from_one_address",
                run=self.refunds.scenario_three_inputs_from_one_address,
                payer_pol=Decimal("0.8"),
                needs_operator_account=True,
            ),
            PolygonLiveScenario(
                name="payment_with_too_little_gas_is_not_credited",
                run=self.payments.scenario_payment_with_too_little_gas_is_not_credited,
                payer_pol=Decimal("1.25"),
            ),
            PolygonLiveScenario(
                name="usdc_paid_exactly",
                run=self.tokens.scenario_usdc_paid_exactly,
                payer_pol=Decimal("0.2"),
                payer_tokens={"USDC": "1"},
            ),
            PolygonLiveScenario(
                name="usdt_underpaid_then_topped_up",
                run=self.tokens.scenario_usdt_underpaid_then_topped_up,
                payer_pol=Decimal("0.3"),
                payer_tokens={"USDT": "1"},
            ),
            PolygonLiveScenario(
                name="usdc_overpaid_refunded_by_itself",
                run=self.tokens.scenario_usdc_overpaid_refunded_by_itself,
                payer_pol=Decimal("0.2"),
                needs_operator_account=True,
                payer_tokens={"USDC": "2"},
                float_payout_tokens={"USDC": "1.5"},
            ),
        ]

    async def run(self, arguments: list[str]) -> int:
        """The process's exit code."""
        try:
            return await self.run_chosen_command(arguments)
        finally:
            try:
                await self.delete_live_account()
            finally:
                await self.refunds.finish_nonce_races()
                await self.live.http_client.aclose()

    async def delete_live_account(self) -> None:
        """Delete the account the wrapper signed up (its passkey and sessions cascade; its invoices keep no account).
        ``pay_invoice`` has none: the wrapper runs it without signing an account up."""
        if (username := self.live.settings.account_username) is None:
            return
        deleted = await self.live.database.fetch_rows(
            "DELETE FROM accounts WHERE username = %s RETURNING id", parameters=(username,)
        )
        self.log.write("live_account_deleted", count=len(deleted))

    async def run_chosen_command(self, arguments: list[str]) -> int:
        match arguments:
            case ["pay_invoice", *payment_arguments]:
                return await PolygonLiveInvoicePayment(self.live).run(payment_arguments)
            case ["return_leftovers"]:
                await self.live.funds.return_leftovers()
                return 0
            case ["settle_abandoned_refund", invoice_id, operation_id, nonce_taking_hash]:
                return await self.settle_abandoned_refund(
                    invoice_id, operation_id=operation_id, nonce_taking_hash=nonce_taking_hash
                )
            case scenario_names:
                return await self.run_named_scenarios(scenario_names)

    async def settle_abandoned_refund(self, invoice_id: str, *, operation_id: str, nonce_taking_hash: str) -> int:
        if (token_problem := self.find_operator_token_problem()) is not None:
            self.log.print_error(f"{token_problem}; not starting")
            return 2
        # The abandoned refund's invoice was made with the operator account's token, so it is read with it.
        self.live.gateway.operator_account_invoice_ids.add(invoice_id)
        try:
            result = await self.refunds.settle_abandoned_refund(
                invoice_id, operation_id=int(operation_id), nonce_taking_hash=nonce_taking_hash
            )
        finally:
            await self.live.funds.return_leftovers()
        self.log.print_result(result)
        return 0

    def find_operator_token_problem(self) -> str | None:
        """Why the refund scenarios cannot run, or None."""
        if has_secret_value(self.live.settings.operator_api_token):
            return None
        return "PAY_LIVE_OPERATOR_API_TOKEN is not set: only an operator account's invoices get float refunds"

    async def run_named_scenarios(self, scenario_names: list[str]) -> int:
        """A scenario named twice runs, and is funded, twice."""
        known_scenarios = {scenario.name: scenario for scenario in self.list_scenarios()}
        if unknown_names := [name for name in scenario_names if name not in known_scenarios]:
            self.log.print_error(f"unknown scenarios {unknown_names}; known: {list(known_scenarios)}")
            return 2
        scenarios = [known_scenarios[name] for name in scenario_names or known_scenarios]
        # Left out before the float checks and the payer's funding, so they neither stop the run nor cost it.
        skipped_results: dict[str, dict[str, object]] = {}
        if (token_problem := self.find_operator_token_problem()) is not None:
            skipped_results = {
                scenario.name: {"outcome": "skipped", "reason": token_problem}
                for scenario in scenarios
                if scenario.needs_operator_account
            }
            scenarios = [scenario for scenario in scenarios if not scenario.needs_operator_account]
            for name, skipped_result in skipped_results.items():
                self.log.write(name, phase="end", **skipped_result)
        if (start_problem := await self.find_start_problem(scenarios)) is not None:
            self.log.print_error(start_problem)
            return 2
        operator_address = self.live.accounts.operator.address
        operator_balance_before = await self.live.chain.read_native_balance(operator_address)
        await self.live.funds.fund_payer(scenarios, operator_balance=operator_balance_before)
        results = {**skipped_results, **await self.run_funded_scenarios(scenarios)}
        await self.wait_until_nothing_is_in_flight()
        operator_balance_after = await self.live.chain.read_native_balance(operator_address)
        self.log.print_result(
            {
                "results": {name: result["outcome"] for name, result in results.items()},
                "operator_pol_before": operator_balance_before / 10**18,
                "operator_pol_after": operator_balance_after / 10**18,
                "run_cost_pol": (operator_balance_before - operator_balance_after) / 10**18,
            }
        )
        return 0 if all(result["outcome"] != "failed" for result in results.values()) else 1

    async def find_start_problem(self, scenarios: list[PolygonLiveScenario]) -> str | None:
        """Why the run must not start, or None."""
        # First, so a crashed run's taken-but-unsent nonce is filled even while the watcher's operations wait behind it
        # (they would never leave "in flight" otherwise); a nonce an operation holds is skipped.
        if (nonce_problem := await self.live.operator.prepare_nonces()) is not None:
            return f"{nonce_problem}; not starting"
        if in_flight := await self.live.operator.count_operations_in_flight():
            return f"{in_flight} operations in flight; not starting"
        if token_shortfalls := await self.live.funds.find_token_shortfalls(scenarios):
            return (f"the token float is short: {'; '.join(token_shortfalls)}. Leave those scenarios out, or fund the "
                    "operator by hand; not starting")  # fmt: skip
        return None

    async def run_funded_scenarios(self, scenarios: list[PolygonLiveScenario]) -> dict[str, dict[str, object]]:
        results: dict[str, dict[str, object]] = {}
        try:
            for scenario in scenarios:
                self.log.write(scenario.name, phase="start")
                results[scenario.name] = await self.run_scenario(scenario)
                self.log.write(scenario.name, phase="end", **results[scenario.name])
        finally:
            await self.live.funds.return_leftovers()
        return results

    async def run_scenario(self, scenario: PolygonLiveScenario) -> dict[str, object]:
        try:
            return {"outcome": "passed", **await scenario.run()}
        except SkipTest as skipped:
            return {"outcome": "skipped", "reason": str(skipped)}
        # Broad on purpose: one scenario's crash (an HTTP error, a KeyError) must not skip the rest.
        except Exception as error:  # noqa: BLE001
            return {"outcome": "failed", "error": f"{type(error).__name__}: {error}"}

    async def wait_until_nothing_is_in_flight(self) -> None:
        """A scenario can end before another invoice's sweep lands; the cost counts once nothing is in flight."""
        deadline = time.monotonic() + 600
        while await self.live.operator.count_operations_in_flight():
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(5)


if __name__ == "__main__":
    sys.exit(uvloop.run(PolygonLiveFlow(PolygonLiveRun(PolygonLiveSettings())).run(sys.argv[1:])))
