"""End-to-end run on an anvil fork of Polygon mainnet, by hand when a change needs it.

    uv run --project backend python e2e/polygon_fork_flow.py [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

The scenarios drive the API and the chain directly, one after another, and each one's docstring says what it checks.
Each pays its own fresh destination, except those with refunds: they pay the operator's own address, the only receiver
the float refunds for.
"""

import sys

from scenarios.api_token_scenarios import APITokenScenarios
from scenarios.discord_message_scenarios import DiscordMessageScenarios
from scenarios.invoice_api_scenarios import InvoiceAPIScenarios
from scenarios.invoice_payment_scenarios import InvoicePaymentScenarios
from scenarios.invoice_schedule_scenarios import InvoiceScheduleScenarios
from scenarios.late_settlement_scenarios import LateSettlementScenarios
from scenarios.merchant_operations_scenarios import MerchantOperationsScenarios
from scenarios.operator_key_scenarios import OperatorKeyScenarios
from scenarios.operator_safety_net_scenarios import OperatorSafetyNetScenarios
from scenarios.refund_scenarios import RefundScenarios
from scenarios.static_deposit_address_scenarios import StaticDepositAddressScenarios
from stack.flow_command import FlowCommand, Scenarios
from stack.fork_stack import ForkStack
import uvloop


class PolygonForkScenarios:
    """This flow's scenarios in the order they run. The operator's safety net comes first, while the stack is clean."""

    def __init__(self, stack: ForkStack) -> None:
        # All made before the stack starts: each registers its payers, which the start gives the native coin.
        self.safety_net = OperatorSafetyNetScenarios(stack)
        self.payments = InvoicePaymentScenarios(stack)
        self.refunds = RefundScenarios(stack)
        self.late_settlements = LateSettlementScenarios(stack)
        self.api_tokens = APITokenScenarios(stack)
        self.discord_messages = DiscordMessageScenarios(stack)
        self.invoice_api = InvoiceAPIScenarios(stack)
        self.operator_keys = OperatorKeyScenarios(stack)
        self.merchant_operations = MerchantOperationsScenarios(stack)
        self.static_deposit_addresses = StaticDepositAddressScenarios(stack)
        self.invoice_schedules = InvoiceScheduleScenarios(stack)

    def scenarios(self) -> Scenarios:
        in_order = [
            self.safety_net.scenario_reconcile_names_and_alerts_a_failed_sweep,
            self.safety_net.scenario_frozen_watcher_turns_unhealthy,
            self.payments.scenario_usdc_paid_exactly,
            self.payments.scenario_eur_underpaid_then_topped_up,
            self.payments.scenario_overpaid_then_refunded,
            self.payments.scenario_expired_then_paid_late,
            self.payments.scenario_third_party_sweep,
            self.payments.scenario_payment_reorged_out_before_finality,
            self.refunds.scenario_refund_attempt_abandoned,
            self.refunds.scenario_refund_beyond_the_float_waits_while_sweeps_go_on,
            self.refunds.scenario_refund_to_an_eip7702_account,
            self.safety_net.scenario_operator_out_of_gas_sweep_waits,
            self.refunds.scenario_underpaid_refund_only_after_the_payment_window,
            self.payments.scenario_three_inputs_then_the_rest_refunded,
            self.payments.scenario_accept_partial_after_a_third_party_sweep,
            self.payments.scenario_paid_inside_the_quote_final_after_it,
            self.payments.scenario_token_payment_reorged_to_another_log_index,
            self.payments.scenario_top_up_final_after_the_deadline,
            self.late_settlements.scenario_refunds_wait_for_a_price_then_go_once,
            self.late_settlements.scenario_stray_payment_past_the_block_scan_then_attributed,
            self.late_settlements.scenario_payment_credited_before_its_sender_is_found,
            self.late_settlements.scenario_refund_final_applied_once_after_a_failed_resolve,
            self.late_settlements.scenario_refund_needs_owner_applied_once_after_a_failed_resolve,
            self.late_settlements.scenario_sweep_failure_applied_once_after_a_failed_resolve,
            self.safety_net.scenario_deposit_recovered_after_its_invoice_row_is_lost,
            self.api_tokens.scenario_api_token_invoice_paid_with_signed_webhook,
            self.discord_messages.scenario_discord_messages_for_invoice_events,
            self.safety_net.scenario_frozen_token_skipped_by_hand,
            self.safety_net.scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late,
            self.invoice_api.scenario_refreshed_order_paid_and_late_money_on_the_old_deposit,
            self.api_tokens.scenario_api_token_merchant_routes_and_invoice_callback,
            self.invoice_api.scenario_request_and_list_shapes,
            self.operator_keys.scenario_sweeps_spread_over_the_sweeper_keys,
            self.operator_keys.scenario_treasury_tops_up_a_drained_refund_key,
            self.operator_keys.scenario_treasury_tops_up_a_sweeper_with_no_gas,
            self.operator_keys.scenario_treasury_allowance_exhausted_alerts_once,
            self.operator_keys.scenario_sweeper_used_elsewhere_is_frozen,
            self.operator_keys.scenario_retired_sweeper_returns_to_the_treasury,
            self.merchant_operations.scenario_merchant_operations,
            self.static_deposit_addresses.scenario_static_deposit_address,
            self.invoice_schedules.scenario_invoice_schedules,
        ]
        return {scenario.__name__: scenario for scenario in in_order}


if __name__ == "__main__":
    command = FlowCommand(
        flow_name="polygon_fork_flow",
        description="End-to-end run on an anvil fork of Polygon mainnet, by hand when a change needs it.",
    )
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    scenarios = command.select_scenarios(PolygonForkScenarios(stack).scenarios(), scenario_names=options.scenario_names)
    sys.exit(uvloop.run(stack.run_scenarios(scenarios)))
