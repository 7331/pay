"""End-to-end run on an anvil fork of Polygon mainnet, by hand when a change needs it.

    uv run --project backend python e2e/polygon_fork_flow.py [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

The scenarios drive the API and the chain directly, one after another, and each one's docstring says what it checks.
Each pays its own fresh destination, except those with refunds: they pay the operator's own address, the only receiver
the float refunds for.
"""

import sys

from api_token_webhook_scenarios import APITokenWebhookScenarios
from deferred_refund_scenarios import DeferredRefundScenarios
from discord_message_scenarios import DiscordMessageScenarios
from failed_resolve_scenarios import FailedResolveScenarios
from flow_command import FlowCommand, Scenarios
from fork_stack import ForkStack
from frozen_token_scenarios import FrozenTokenScenarios
from invoice_api_scenarios import InvoiceAPIScenarios
from invoice_callback_scenarios import InvoiceCallbackScenarios
from invoice_payment_scenarios import InvoicePaymentScenarios
from invoice_schedule_scenarios import InvoiceScheduleScenarios
from merchant_operations_scenarios import MerchantOperationsScenarios
from operator_key_scenarios import OperatorKeyScenarios
from operator_safety_net_scenarios import OperatorSafetyNetScenarios
from payment_finality_scenarios import PaymentFinalityScenarios
from refund_scenarios import RefundScenarios
from static_deposit_address_scenarios import StaticDepositAddressScenarios
import uvloop


class PolygonForkScenarios:
    """This flow's scenarios in the order they run. The operator's safety net comes first, while the stack is clean."""

    def __init__(self, stack: ForkStack) -> None:
        # All made before the stack starts: each registers its payers, which the start gives the native coin.
        self.safety_net = OperatorSafetyNetScenarios(stack)
        self.payments = InvoicePaymentScenarios(stack)
        self.payment_finality = PaymentFinalityScenarios(stack)
        self.refunds = RefundScenarios(stack)
        self.deferred_refunds = DeferredRefundScenarios(stack)
        self.failed_resolves = FailedResolveScenarios(stack)
        self.api_token_webhook = APITokenWebhookScenarios(stack)
        self.discord_messages = DiscordMessageScenarios(stack)
        self.frozen_token = FrozenTokenScenarios(stack)
        self.invoice_api = InvoiceAPIScenarios(stack)
        self.invoice_callback = InvoiceCallbackScenarios(stack)
        self.operator_keys = OperatorKeyScenarios(stack)
        self.merchant_operations = MerchantOperationsScenarios(stack)
        self.static_deposit_addresses = StaticDepositAddressScenarios(stack)
        self.invoice_schedules = InvoiceScheduleScenarios(stack)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_reconcile_alerts_and_watcher_health": self.safety_net.scenario_reconcile_alerts_and_watcher_health,
            "scenario_usdc_paid_exactly": self.payments.scenario_usdc_paid_exactly,
            "scenario_eur_underpaid_then_topped_up": self.payments.scenario_eur_underpaid_then_topped_up,
            "scenario_overpaid_then_refunded": self.payments.scenario_overpaid_then_refunded,
            "scenario_expired_then_paid_late": self.payments.scenario_expired_then_paid_late,
            "scenario_third_party_sweep": self.payments.scenario_third_party_sweep,
            "scenario_payment_reorged_out_before_finality": self.payment_finality.scenario_payment_reorged_out_before_finality,
            "scenario_refund_attempt_abandoned": self.refunds.scenario_refund_attempt_abandoned,
            "scenario_refund_beyond_the_float_waits_while_sweeps_go_on": self.refunds.scenario_refund_beyond_the_float_waits_while_sweeps_go_on,
            "scenario_refund_to_an_eip7702_account": self.refunds.scenario_refund_to_an_eip7702_account,
            "scenario_operator_out_of_gas_sweep_waits": self.safety_net.scenario_operator_out_of_gas_sweep_waits,
            "scenario_underpaid_refund_only_after_the_payment_window": self.refunds.scenario_underpaid_refund_only_after_the_payment_window,
            "scenario_three_inputs_then_the_rest_refunded": self.payments.scenario_three_inputs_then_the_rest_refunded,
            "scenario_accept_partial_after_a_third_party_sweep": self.payments.scenario_accept_partial_after_a_third_party_sweep,
            "scenario_paid_inside_the_quote_final_after_it": self.payment_finality.scenario_paid_inside_the_quote_final_after_it,
            "scenario_token_payment_reorged_to_another_log_index": self.payment_finality.scenario_token_payment_reorged_to_another_log_index,
            "scenario_top_up_final_after_the_deadline": self.payment_finality.scenario_top_up_final_after_the_deadline,
            "scenario_refunds_wait_for_a_price_then_go_once": self.deferred_refunds.scenario_refunds_wait_for_a_price_then_go_once,
            "scenario_stray_payment_past_the_block_scan_then_attributed": self.deferred_refunds.scenario_stray_payment_past_the_block_scan_then_attributed,
            "scenario_payment_credited_before_its_sender_is_found": self.deferred_refunds.scenario_payment_credited_before_its_sender_is_found,
            "scenario_refund_final_applied_once_after_a_failed_resolve": self.failed_resolves.scenario_refund_final_applied_once_after_a_failed_resolve,
            "scenario_refund_needs_owner_applied_once_after_a_failed_resolve": self.failed_resolves.scenario_refund_needs_owner_applied_once_after_a_failed_resolve,
            "scenario_sweep_failure_applied_once_after_a_failed_resolve": self.failed_resolves.scenario_sweep_failure_applied_once_after_a_failed_resolve,
            "scenario_deposit_recovered_after_its_invoice_row_is_lost": self.safety_net.scenario_deposit_recovered_after_its_invoice_row_is_lost,
            "scenario_api_token_invoice_paid_with_signed_webhook": self.api_token_webhook.scenario_api_token_invoice_paid_with_signed_webhook,
            "scenario_discord_messages_for_invoice_events": self.discord_messages.scenario_discord_messages_for_invoice_events,
            "scenario_frozen_token_skipped_by_hand": self.frozen_token.scenario_frozen_token_skipped_by_hand,
            "scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late": self.frozen_token.scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late,
            "scenario_refreshed_order_paid_and_late_money_on_the_old_deposit": self.invoice_api.scenario_refreshed_order_paid_and_late_money_on_the_old_deposit,
            "scenario_api_token_merchant_routes_and_invoice_callback": self.invoice_callback.scenario_api_token_merchant_routes_and_invoice_callback,
            "scenario_request_and_list_shapes": self.invoice_api.scenario_request_and_list_shapes,
            **self.operator_keys.scenarios(),
            **self.merchant_operations.scenarios(),
            **self.static_deposit_addresses.scenarios(),
            **self.invoice_schedules.scenarios(),
        }


if __name__ == "__main__":
    command = FlowCommand(flow_name="polygon_fork_flow", description=(__doc__ or "").splitlines()[0])
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    scenarios = command.select_scenarios(PolygonForkScenarios(stack).scenarios(), scenario_names=options.scenario_names)
    sys.exit(uvloop.run(stack.run_scenarios(scenarios)))
