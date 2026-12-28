"""End-to-end run on live Polygon mainnet against the production stack (PLAN.md section 12). Run by hand:

    e2e/run_live_flow.sh [scenario ...]        # all scenarios when none is named
    e2e/run_live_flow.sh return_leftovers      # only send the payers' leftovers back
    e2e/run_live_flow.sh settle_abandoned_refund <invoice id> <operation id> <nonce-taking hash>
                                               # finish an abandoned-refund run stopped after its race
    e2e/run_live_flow.sh pay_invoice <invoice id> <amount> [symbol]
                                               # pay an existing invoice <amount> USDC (or USDT, POL) from a payer the
                                               # float funds; run it twice for an underpay then a top-up

The wrapper runs this file in a one-off container of the production `watcher` service, beside copies of the modules it
imports (every polygon_live_*.py and live_*.py, flow_checks.py, json_documents.py: one named otherwise must be added to
the wrapper), so it holds production's settings (operator key, database URL) and networks (the database, the API as
http://api:8000, the public RPCs), and can call the operator CLI (`python -m app.cli`) itself. The account session comes
in as PAY_LIVE_ACCOUNT_SESSION_TOKEN and its username as PAY_LIVE_ACCOUNT_USERNAME: the wrapper first signs up a
throwaway account (payout address `PAY_DEFAULT_DESTINATION_ADDRESS`) on `/` in headless Chromium with a virtual passkey
(e2e/account_passkey_session.py), and the run deletes that account, and so its passkey and sessions, at the end.
`pay_invoice` uses no account: it reads and picks the invoice's coin through the public routes, as the payer page does,
so the wrapper signs nobody up.

Real money: payers derived from the operator key are funded from the operator float for the run and their
leftovers go back to the operator at the end (a crashed run's, at the next run). The operator key's own sends take
their nonces from the gateway's allocator (`operator_nonces`), as the watcher does, so its leak check never sees a
nonce it did not hand out (2026-10-13): the run refuses to start when the chain's `latest` count is past the row, reads
fees and gas, then takes each nonce in its own committed `UPDATE ... RETURNING` before signing, fills that nonce at
once with a 0-value transfer to itself when anything fails before an endpoint accepted the send, and first (before
its in-flight check, since the watcher's operations would wait behind it) fills any nonce a crashed run took but never
sent. With no sweeper keys the refund key signs every sweep, and one unused nonce would stall them all.
Invoices name the operator as their destination, so swept money returns to the float and a run costs gas only, except
the refund scenarios: refunds are only for an operator account's own invoices paying `PAY_DEFAULT_DESTINATION_ADDRESS`,
so theirs are made with that account's API token (PAY_LIVE_OPERATOR_API_TOKEN, which the wrapper reads from the file
PAY_LIVE_OPERATOR_API_TOKEN_FILE names; never printed; unset, those scenarios are skipped and say why) and pay that
address, and the invoice amount moves from the float to the owner's payout wallet. Nothing is written to disk. A
scenario that needs more POL float than the operator holds is skipped and says so; a token float too small for the
chosen token scenarios (the refund key's top-up target, chains.toml) refuses the run up front, naming them.
Results print as JSON lines, then one summary.
"""

import asyncio
from decimal import Decimal
import sys
import time
from unittest import SkipTest

from live_flow_settings import PolygonLiveSettings
from polygon_live_chain import WEI_PER_POL
from polygon_live_input_scenarios import PolygonLiveInputScenarios
from polygon_live_invoice_payment import PolygonLiveInvoicePayment
from polygon_live_payment_scenarios import PolygonLivePaymentScenarios
from polygon_live_refund_scenarios import PolygonLiveRefundScenarios
from polygon_live_run import PolygonLiveRun
from polygon_live_scenario import PolygonLiveScenario
from polygon_live_token_scenarios import PolygonLiveTokenScenarios
import uvloop

OPERATOR_ACCOUNT_API_TOKEN_MISSING = (
    "PAY_LIVE_OPERATOR_API_TOKEN is not set: only an operator account's invoices get float refunds"  # noqa: S105
)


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
        username = self.live.settings.account_username
        if username is None:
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
        if not self.has_operator_account():
            self.log.print_error(f"{OPERATOR_ACCOUNT_API_TOKEN_MISSING}; not starting")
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

    def has_operator_account(self) -> bool:
        return bool(self.live.settings.operator_api_token.get_secret_value())

    async def run_named_scenarios(self, scenario_names: list[str]) -> int:
        """A scenario named twice runs, and is funded, twice."""
        known_scenarios = {scenario.name: scenario for scenario in self.list_scenarios()}
        unknown_names = [name for name in scenario_names if name not in known_scenarios]
        if unknown_names:
            self.log.print_error(f"unknown scenarios {unknown_names}; known: {list(known_scenarios)}")
            return 2
        scenarios = [known_scenarios[name] for name in scenario_names or known_scenarios]
        # Left out before the float checks and the payer's funding, so they neither refuse the run nor cost it.
        skipped_results: dict[str, dict[str, object]] = {}
        if not self.has_operator_account():
            skipped_results = {
                scenario.name: {"outcome": "skipped", "reason": OPERATOR_ACCOUNT_API_TOKEN_MISSING}
                for scenario in scenarios
                if scenario.needs_operator_account
            }
            scenarios = [scenario for scenario in scenarios if not scenario.needs_operator_account]
            for name, skipped_result in skipped_results.items():
                self.log.write(name, phase="end", **skipped_result)
        refusal = await self.find_start_problem(scenarios)
        if refusal is not None:
            self.log.print_error(refusal)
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
                "operator_pol_before": operator_balance_before / WEI_PER_POL,
                "operator_pol_after": operator_balance_after / WEI_PER_POL,
                "run_cost_pol": (operator_balance_before - operator_balance_after) / WEI_PER_POL,
            }
        )
        return 0 if all(result["outcome"] != "failed" for result in results.values()) else 1

    async def find_start_problem(self, scenarios: list[PolygonLiveScenario]) -> str | None:
        """Why the run must not start, or None."""
        # First, so a crashed run's taken-but-unsent nonce is filled even while the watcher's operations wait behind it
        # (they would never leave "in flight" otherwise); a nonce an operation holds is skipped.
        nonce_problem = await self.live.operator.prepare_nonces()
        if nonce_problem is not None:
            return f"{nonce_problem}; not starting"
        in_flight = await self.live.operator.count_operations_in_flight()
        if in_flight:
            return f"{in_flight} operations in flight; not starting"
        token_shortfalls = await self.live.funds.find_token_shortfalls(scenarios)
        if token_shortfalls:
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
        while await self.live.operator.count_operations_in_flight() and time.monotonic() < deadline:
            await asyncio.sleep(5)


if __name__ == "__main__":
    sys.exit(uvloop.run(PolygonLiveFlow(PolygonLiveRun(PolygonLiveSettings())).run(sys.argv[1:])))
