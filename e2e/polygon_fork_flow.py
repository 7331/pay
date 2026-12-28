"""End-to-end run on an anvil fork of Polygon mainnet (PLAN.md section 12). Run by hand when a change needs it:

    uv run --project backend python e2e/polygon_fork_flow.py [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

The stack (anvil fork, factory, migrate, api, watcher, a signed-up account) comes from e2e/fork_stack.py. The
scenarios drive the API and the chain directly and run one after another. Each has its own fresh destination, except
those with refunds: those pay the operator's own address, the only receiver the float refunds for (PLAN.md section 6):

0. The operator's safety net, first while the stack is clean: `reconcile` exits 0; a sweep that reverts leaves a
   paid deposit unswept, `reconcile` exits 1 naming it and one `operator.alert` lands on the operator's account;
   swept by hand it is clean again; a frozen watcher's container turns unhealthy, then healthy once thawed.
1. USDC invoice paid exactly.
2. POL invoice priced in EUR, underpaid, then topped up.
3. POL invoice overpaid: the excess goes back to the sender by itself once final (from the operator float).
4. An invoice left to expire, paid late, swept by the rescan.
5. A third party sweeping a deposit before the watcher does.
6. A payment seen at ``latest`` and reorged out before finality (an abandoned transaction id): nothing is credited,
   then a new payment is credited once.
7. A refund attempt whose nonce another operator transaction takes (the attempt is abandoned): the refund waits for
   the owner as ``needs_owner`` with its amount reserved, the owner's ``refunds mark-unpaid --nonce-taken-by`` (the
   transaction that took the nonce; refused without it or with the attempt's own hash) frees it, no automatic
   second refund follows, and the payer's signed request pays it.
8. A refund larger than the operator float waits as ``waiting_for_float`` while a later sweep still goes out; topped
   up, the float pays it.
9. A refund to an EIP-7702 account (receiving runs code, so 21,000 gas would revert).
10. No operator key can pay a sweep's gas (the sweepers and the refund key): the sweep waits, then goes out once one
    has gas.
11. Underpaid: no refund inside the payment window; after it a signed request pays it back (replay and wrong signer
    refused).
12. One address pays in three inputs until past the amount; the rest goes back by itself once final.
13. Underpaid, swept by a third party, then accept-partial-payment: no sweep of an empty deposit; it closes as paid.
14. A payment mined while its quote is live but final only after it lapsed: credited at the quote, paid.
15. A USDC payment seen at ``latest``, re-mined by a reorg behind another transfer at a new log index: one final
    row at its canonical block and log index, credited once.
16. The POL price feed reverts while wrong-coin money and an overpay go final: no refund, a deferral logged, the
    overpaid invoice swept and closed; once the feed answers again each goes back by itself, exactly once.
17. Wrong-coin POL sent while the watcher is stopped, 300 blocks before it comes back (past its native block scan):
    a final row with no sender, `owner_settles`, the event recorded and nothing sent; the operator's
    `record-stray-payment-from-transaction` then attributes it and it goes back by itself, exactly once.
18-20. An operation's outcome and its invoice effect commit together: the watcher, made to fail between the two
    (`PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE`, read on `local_fork` only), leaves a refund `mined` (going `final`), a
    refund `broadcast` (going `needs_owner`) and a sweep `pending` (failing) with no event; restarted without it, each
    resolves and `invoice.refunded`, `refund.needs_owner`, `invoice.sweep_failed` (with `is_sweep_blocked`) land once.
21. A deposit whose invoice row is lost before the sweep (Postgres gone, the host alive): the stored salt is the
    HMAC of the id under the stack's `PAY_INVOICE_SALT_SEED`, the API's `invoice_create` line names the deposit and
    destination (never the salt or seed), `recover-deposit --from-log -` fed that line (with an unreachable database)
    predicts the same address and shows its USDC and POL, and its printed sweep call, sent by a third party, moves
    both to the destination (PLAN.md section 3, 2026-10-12).
22. API tokens and signed webhooks (PLAN.md section 8.3, 2026-10-12): a fresh account makes a token and sets a
    webhook (a receiver container on the stack's network) on /settings and sends a test event; the token creates a
    USDC invoice with an order_id and metadata (a repeat returns the same invoice), finds it by ``?order_id=`` and is
    refused on a cookie-only route; paid on the fork, ``invoice.paid`` arrives signed (Standard Webhooks), answered
    500 once and delivered again under the same webhook-id; revoked, the token gets 401.
23. Discord messages (PLAN.md section 8.4, 2026-10-13): a fresh account sets a Discord webhook on /settings (the
    receiver container stands in for discord.com, `PAY_E2E_DISCORD_API_BASE_URL`, read on `local_fork` only) and
    sends a test message; its paid invoice's "Paid" line arrives with no mentions parsed and the note's markdown
    escaped, answered 429 once and sent again after `retry_after`; a webhook Discord answers 404 Unknown Webhook for
    is marked deleted, /settings says so, and nothing more is sent to it. The operator's account, whose passkey went
    with the browser that signed it up, gets one through `mint-passkey-enrollment-link` and sets its own Discord
    webhook; `record-operator-alert --kind backup_failed` then lands there as a "Needs the operator" line, escaped, no
    mentions parsed (2026-10-13). On /settings it then adds a passkey and deletes the enrolled one, each after a
    passkey check of the account, and both land as account events; the session-only `DELETE` of a passkey is gone.
24. A frozen token (USDC blacklists the destination) reverts a USDC deposit's sweep, POL included: the invoice is
    ``is_sweep_blocked``; ``sweep-invoice --skip-token USDC`` moves the POL and leaves the USDC (the native coin cannot be
    skipped, an unknown symbol is refused), the next sweep listing USDC blocks it again, and once unblacklisted a plain
    ``sweep-invoice`` moves the USDC (2026-10-13).
25. An expired order replaced (``replace_expired``, 2026-10-21): a new invoice with a new deposit, paid; money sent
    to the old deposit afterwards is late money on the old invoice, swept, and the new one does not move; an order
    whose expired invoice got late money is refused.
26. API token merchant routes and a per-invoice callback (2026-10-21): cancel, accept-partial-payment, quantity links
    and the invoice events by token; ``callback_url`` refused without an account webhook, then ``invoice.paid`` delivered
    there signed with the webhook secret; ``return_url`` and ``success_url`` in the answers.
27-31. Operator keys and the treasury Safe (2026-10-13, ``operator_key_scenarios.py``): sweeps paid in one block go
    to different sweepers; a treasury Safe made by ``treasury create-safe`` and set up by ``treasury execute-setup``
    tops a drained refund key back to its target; a used-up allowance pulls nothing and alerts once; a sweeper used
    outside the gateway is frozen, alerted and skipped, then unfrozen; a retired sweeper returns what it holds to the
    Safe and gets no more sweeps.
30. Merchant operations (2026-10-21, ``merchant_operations_scenarios.py``): ``GET /rates``; a fresh account's paid
    invoice in the CSV export by token and by session; a sample of every webhook event type, signed and marked as a
    test; the developer docs' example responses captured, anonymised and compared with the committed file.
31. Static deposit addresses (PLAN.md section 17, 2026-10-21, ``static_deposit_address_scenarios.py``): an API
    token creates a customer's address twice and gets the same one, its salt the domain-separated HMAC; a USDC payment
    is credited once at 5.00 USD, swept to the payout address, signed at the webhook and listed by the token's
    ``GET /events``; moved to the cold scan tier, a second payment is still credited and puts the address back in the
    hot tier.
32. Invoice schedules (PLAN.md section 18, 2026-10-21, ``invoice_schedule_scenarios.py``): a daily schedule moved due
    in SQL bills each period exactly once (a rewound schedule included), ``schedule.invoice_created`` reaches the
    webhook, a scheduled invoice is paid, pause skips a period, resume bills from the next, cancel ends it; a
    one-invoice schedule completes; the schedule routes' example responses for the docs.
33. The shapes a client is most likely to get wrong: before the payer's pick an invoice names no network, no coin and
    no deposit, only its ``payment_options``; a quantity link answers no invoices, its own list route pages them by
    ``next_cursor``; a request field the API does not take is refused by its name, never ignored.
34. A top-up mined before an underpaid invoice's ``underpaid_open_until`` but final only after it: the invoice stays
    open until the top-up is final, then it is paid, with nothing flagged late.
35. A native payment made while the watcher is down, under more blocks than one tick reads: credited at once, its sender
    found by later ticks, and the overpaid part refunded to them once.

Where they are: `invoice_payment_scenarios.py` (1-5, 12, 13), `payment_finality_scenarios.py` (6, 14, 15, 34),
`refund_scenarios.py` (7-9, 11), `operator_safety_net_scenarios.py` (0, 10, 21), `deferred_refund_scenarios.py` (16, 17, 35),
`failed_resolve_scenarios.py` (18-20), `api_token_webhook_scenarios.py` (22), `discord_message_scenarios.py` (23),
`frozen_token_scenarios.py` (24), `invoice_api_scenarios.py` (25, 33), `invoice_callback_scenarios.py` (26) and the
modules named above. This file puts them in order.

Payers are fresh local keys, the refund key is anvil's dev account #0 and the three sweeper keys are fresh local keys;
nothing is sent to a real network. The log
goes to the scratch folder; the stack is removed at the end unless --keep-stack.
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
