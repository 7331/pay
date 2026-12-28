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

Payers are fresh local keys, the refund key is anvil's dev account #0 and the three sweeper keys are fresh local keys;
nothing is sent to a real network. The log
goes to the scratch folder; the stack is removed at the end unless --keep-stack.
"""

import asyncio
from collections.abc import Callable
from decimal import Decimal
from functools import partial
import hmac
import json
import re
import secrets
import sys
import time

from account_passkey_session import VIRTUAL_AUTHENTICATOR_OPTIONS
from account_settings_page import PASSKEY_STEP_TIMEOUT_MILLISECONDS, AccountSettingsPage
from eth_abi import encode
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from eth_utils import keccak
from flow_checks import FlowChecks
from flow_command import FlowCommand, Scenarios
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from gateway_api import SCENARIO_TIMEOUT_SECONDS
import httpx
from invoice_schedule_scenarios import InvoiceScheduleScenarios
from merchant_operations_scenarios import MerchantOperationsScenarios
from operator_key_scenarios import OperatorKeyScenarios
from playwright.async_api import Browser, CDPSession, Page, Route, async_playwright, expect
from stack_accounts import DEV_ADDRESSES, DEV_PRIVATE_KEYS
from stack_addresses import StackAddresses
from standardwebhooks import Webhook
from static_deposit_address_scenarios import StaticDepositAddressScenarios
import uvloop

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
API_URL = ADDRESSES.api_url
PUBLIC_BASE_URL = ADDRESSES.public_base_url
FORK_CHAIN_KEY = NETWORK.chain_key
FORK_CHAIN_ID = NETWORK.chain_id
NATIVE_SYMBOL = NETWORK.native_symbol
NATIVE_UNIT_WEI = NETWORK.native_unit_wei
NATIVE_USD_FEED_ADDRESS = NETWORK.native_usd_feed_address
NATIVE_ATTRIBUTION_WINDOW_BLOCKS = NETWORK.native_attribution_window_blocks
USDC_ADDRESS = NETWORK.usdc_address
USDC_BASE_UNITS = NETWORK.usdc_base_units

HARNESS_ACCOUNTS = [Account.create() for _ in range(26)]
API_TOKEN_SCENARIO_PAYER = Account.create()
DISCORD_SCENARIO_PAYER = Account.create()
FROZEN_TOKEN_SCENARIO_PAYER = Account.create()
LAPSED_FROZEN_TOKEN_SCENARIO_PAYER = Account.create()
REFRESH_SCENARIO_PAYER = Account.create()
MERCHANT_ROUTES_SCENARIO_PAYER = Account.create()


async def scenario_usdc_paid_exactly(context: ForkStack) -> dict[str, object]:
    destination = Account.create().address
    payer = HARNESS_ACCOUNTS[0].address
    invoice = await context.api.create_invoice(
        amount="10", currency="USD", asset_symbols=["USDC"], destination_address=destination, note="e2e usdc"
    )
    invoice_id = str(invoice["id"])
    amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
    await context.chain.fund_with_usdc(payer, base_units=100 * USDC_BASE_UNITS)
    transfer_data = "0xa9059cbb" + encode(["address", "uint256"], [invoice["deposit_address"], amount_base_units]).hex()
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer, to=USDC_ADDRESS, data=transfer_data)
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    destination_balance = await context.chain.read_usdc_balance(destination)
    CHECKS.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
    CHECKS.require(
        destination_balance == amount_base_units,
        message=f"destination holds {destination_balance}, expected {amount_base_units}",
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.paid", "invoice.swept"}
    )
    return {"invoice_id": invoice_id, "amount_due": invoice["amount_due"], "price": invoice["price"],
            "destination_usdc_base_units": destination_balance, "account_events": account_event_types}  # fmt: skip


async def scenario_eur_underpaid_then_topped_up(context: ForkStack) -> dict[str, object]:
    destination = Account.create().address
    payer = HARNESS_ACCOUNTS[1].address
    invoice = await context.api.create_invoice(
        amount="2",
        currency="EUR",
        asset_symbols=[NATIVE_SYMBOL],
        destination_address=destination,
        note="e2e eur",
    )
    invoice_id = str(invoice["id"])
    amount_due_wei = context.chain.to_base_units(str(invoice["amount_due"]), decimals=18)
    first_payment_wei = amount_due_wei // 2
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(
            sender=payer, to=str(invoice["deposit_address"]), value_wei=first_payment_wei
        ),
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
    )
    remaining_wei = context.chain.to_base_units(str(invoice["amount_remaining"]), decimals=18)
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer, to=str(invoice["deposit_address"]), value_wei=remaining_wei),
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    destination_balance = await context.chain.read_native_balance(destination)
    CHECKS.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
    CHECKS.require(
        destination_balance == first_payment_wei + remaining_wei, message=f"destination holds {destination_balance} wei"
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.underpaid", "invoice.paid", "invoice.swept"}
    )
    return {"invoice_id": invoice_id, "amount_due": invoice["amount_due"], "price": invoice["price"],
            "payments_wei": [first_payment_wei, remaining_wei], "destination_wei": destination_balance,
            "account_events": account_event_types}  # fmt: skip


async def scenario_overpaid_then_refunded(context: ForkStack) -> dict[str, object]:
    """Overpaid: once final, the excess goes back to its sender by itself once
    final), and the whole deposit goes to the destination (the operator's own: the only one refunds are for)."""
    destination = context.operator_destination_address
    destination_balance_before = await context.chain.read_native_balance(destination)
    payer = HARNESS_ACCOUNTS[2].address
    invoice = await context.api.create_invoice(
        amount="2",
        currency=NATIVE_SYMBOL,
        asset_symbols=[NATIVE_SYMBOL],
        destination_address=destination,
        note="e2e overpaid",
    )
    invoice_id = str(invoice["id"])
    paid_wei = 40 * NATIVE_UNIT_WEI
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer, to=str(invoice["deposit_address"]), value_wei=paid_wei),
    )
    payer_balance_before_refund = await context.chain.read_native_balance(payer)
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep and refund",
        condition=lambda current: context.api.is_last_sweep_final(current) and context.api.is_last_refund_final(current),
    )  # fmt: skip
    CHECKS.require(invoice["status"] == "overpaid", message=f"status {invoice['status']}, expected overpaid")
    refunded_wei = await context.chain.read_native_balance(payer) - payer_balance_before_refund
    expected_refund_wei = paid_wei - 2 * NATIVE_UNIT_WEI
    destination_balance = await context.chain.read_native_balance(destination) - destination_balance_before
    CHECKS.require(
        refunded_wei == expected_refund_wei,
        message=f"payer got {refunded_wei} wei back, expected {expected_refund_wei}",
    )
    CHECKS.require(
        destination_balance == paid_wei, message=f"destination got {destination_balance} wei, expected {paid_wei}"
    )
    CHECKS.require(len(invoice["refunds"]) == 1, message=f"refunds {invoice['refunds']}")
    CHECKS.require(
        invoice["refund_offer"]["unavailable_reason"] == "already_refunded",
        message=f"refund offer {invoice['refund_offer']}",
    )
    second_offer_reply = await context.http_client.post(f"{API_URL}/public/invoices/{invoice_id}/refund-offers")
    CHECKS.require(
        second_offer_reply.status_code >= 400,
        message=f"a refund-offers call after the refund got {second_offer_reply.status_code}",
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.overpaid", "invoice.swept", "invoice.refunded"}
    )
    return {"invoice_id": invoice_id, "refunded_wei": refunded_wei, "destination_wei": destination_balance,
            "refunds": invoice["refunds"], "account_events": account_event_types}  # fmt: skip


async def scenario_expired_then_paid_late(context: ForkStack) -> dict[str, object]:
    destination = Account.create().address
    payer = HARNESS_ACCOUNTS[3].address
    invoice = await context.api.create_invoice(
        amount="1", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=destination,
        note="e2e late", lifetime_seconds=300,
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    # Five minutes is the shortest lifetime; move the deadline instead of waiting it out.
    await context.database.run_sql(
        f"update invoices set expires_at = now() - interval '1 second' where id = '{invoice_id}'"  # noqa: S608
    )
    await context.api.wait_for_invoice(
        invoice_id, description="expired", condition=lambda current: current["status"] == "expired"
    )
    paid_wei = NATIVE_UNIT_WEI
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer, to=str(invoice["deposit_address"]), value_wei=paid_wei),
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="late payment swept",
        condition=lambda current: bool(current["has_late_payment"]) and context.api.is_last_sweep_final(current),
    )  # fmt: skip
    destination_balance = await context.chain.read_native_balance(destination)
    CHECKS.require(
        destination_balance == paid_wei, message=f"destination holds {destination_balance} wei, expected {paid_wei}"
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.expired", "invoice.late_payment", "invoice.swept"}
    )
    return {"invoice_id": invoice_id, "status": invoice["status"], "has_late_payment": invoice["has_late_payment"],
            "destination_wei": destination_balance, "account_events": account_event_types}  # fmt: skip


async def scenario_third_party_sweep(context: ForkStack) -> dict[str, object]:
    destination = Account.create().address
    payer = HARNESS_ACCOUNTS[4].address
    third_party = HARNESS_ACCOUNTS[5].address
    invoice = await context.api.create_invoice(
        amount="1",
        currency=NATIVE_SYMBOL,
        asset_symbols=[NATIVE_SYMBOL],
        destination_address=destination,
        note="e2e third party",
    )
    invoice_id = str(invoice["id"])
    invoice_salt = bytes.fromhex(
        await context.database.run_sql(f"select encode(invoice_salt, 'hex') from invoices where id = '{invoice_id}'")
    )
    sweep_data = "0x" + keccak(text="sweepToDestination(bytes32,address,address[])")[:4].hex()
    sweep_data += encode(["bytes32", "address", "address[]"], [invoice_salt, destination, []]).hex()
    paid_wei = NATIVE_UNIT_WEI
    # Payment and sweep land in one block, before the watcher can see the payment final.
    await context.chain.call("evm_setIntervalMining", 0)
    try:
        payment_hash = await context.chain.send_transaction(
            sender=payer, to=str(invoice["deposit_address"]), value_wei=paid_wei, gas=50_000
        )
        sweep_hash = await context.chain.send_transaction(
            sender=third_party, to=context.factory_addresses[FORK_CHAIN_KEY], data=sweep_data, gas=400_000
        )
        await context.chain.call("evm_mine")
    finally:
        await context.chain.call("evm_setIntervalMining", 1)
    await context.chain.wait_for_receipt(payment_hash)
    await context.chain.wait_for_receipt(sweep_hash)
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="paid", condition=lambda current: current["status"] == "paid"
    )
    # Give the watcher a few ticks to (not) sweep an empty deposit.
    await asyncio.sleep(8)
    invoice = await context.api.read_invoice(invoice_id)
    destination_balance = await context.chain.read_native_balance(destination)
    CHECKS.require(
        destination_balance == paid_wei, message=f"destination holds {destination_balance} wei, expected {paid_wei}"
    )
    CHECKS.require(
        invoice["amount_received"] == "1", message=f"amount_received {invoice['amount_received']}, expected 1"
    )
    # The sweep hid the rise at `latest`; the payment is still attributed once final (2026-10-09).
    payment_hashes = [payment["transaction_hash"] for payment in invoice["payments"]]
    CHECKS.require(payment_hashes == [payment_hash], message=f"payments {invoice['payments']}, expected {payment_hash}")
    account_event_types = await context.database.wait_for_account_events(invoice_id, expected_types={"invoice.paid"})
    return {"invoice_id": invoice_id, "status": invoice["status"], "sweeps": invoice["sweeps"],
            "destination_wei": destination_balance, "account_events": account_event_types}  # fmt: skip


async def request_signed_refund(context: ForkStack, invoice_id: str, *, payer: LocalAccount) -> httpx.Response:
    """Ask for an offer, sign the payer's with ``personal_sign`` and send the request. Another caller asking for an
    offer meanwhile gets the same nonce back: it cannot void the one the payer is signing."""
    offer_reply = await context.http_client.post(f"{API_URL}/public/invoices/{invoice_id}/refund-offers")
    CHECKS.require(
        offer_reply.status_code == 200, message=f"refund-offers: {offer_reply.status_code} {offer_reply.text}"
    )
    offer = next(item for item in offer_reply.json()["items"] if item["to_address"] == payer.address)
    second_reply = await context.http_client.post(f"{API_URL}/public/invoices/{invoice_id}/refund-offers")
    second_offer = next(item for item in second_reply.json()["items"] if item["to_address"] == payer.address)
    CHECKS.require(
        second_offer["nonce"] == offer["nonce"], message="a second refund-offers call replaced the payer's nonce"
    )
    signature = Account.sign_message(encode_defunct(text=offer["message"]), private_key=payer.key).signature
    return await context.http_client.post(
        f"{API_URL}/public/invoices/{invoice_id}/refund-requests",
        json={"nonce": offer["nonce"], "signature": "0x" + signature.hex().removeprefix("0x")},
    )


async def scenario_payment_reorged_out_before_finality(context: ForkStack) -> dict[str, object]:
    payer = HARNESS_ACCOUNTS[6].address
    invoice = await context.api.create_invoice(
        amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=Account.create().address,
        note="e2e reorged payment",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    deposit_address = str(invoice["deposit_address"])
    await context.chain.pause_mining()
    try:
        abandoned_hash = await context.chain.send_transaction(
            sender=payer, to=deposit_address, value_wei=2 * NATIVE_UNIT_WEI
        )
        # One block: `latest` holds the payment, `finalized` (two behind on the fork) does not.
        await context.chain.call("evm_mine")
        await context.api.wait_for_invoice(
            invoice_id, description="confirming", condition=lambda current: current["status"] == "confirming"
        )
        await context.chain.call("anvil_reorg", 1, [])
        CHECKS.require(
            await context.chain.call("eth_getTransactionReceipt", abandoned_hash) is None,
            message="the reorged-out payment still has a receipt",
        )
    finally:
        await context.chain.resume_mining()
    await context.api.wait_for_invoice(
        invoice_id,
        description="awaiting_payment again",
        condition=lambda current: current["status"] == "awaiting_payment",
    )
    # Past the replaced block's finality: still nothing credited, no payment row kept.
    await asyncio.sleep(5)
    invoice = await context.api.read_invoice(invoice_id)
    CHECKS.require(
        invoice["status"] == "awaiting_payment"
        and invoice["amount_received"] in {"0", None}
        and not invoice["payments"],
        message=f"after the reorg: {invoice['status']}, received {invoice['amount_received']}, payments {invoice['payments']}",
    )
    payment_hash = await context.chain.send_transaction(sender=payer, to=deposit_address, value_wei=2 * NATIVE_UNIT_WEI)
    await context.chain.wait_for_receipt(payment_hash)
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    payments = invoice["payments"]
    CHECKS.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
    CHECKS.require(
        isinstance(payments, list) and [payment["transaction_hash"] for payment in payments] == [payment_hash],
        message=f"payments {payments}, expected only {payment_hash}",
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.payment_detected", "invoice.paid", "invoice.swept"}
    )
    CHECKS.require(account_event_types.count("invoice.paid") == 1, message=f"account events {account_event_types}")
    return {"invoice_id": invoice_id, "abandoned_transaction": abandoned_hash, "payment": payment_hash,
            "account_events": account_event_types}  # fmt: skip


async def abandon_automatic_refund_attempt(
    context: ForkStack, *, payer: LocalAccount, note: str
) -> tuple[str, str, str, str]:
    """An overpaid invoice whose automatic refund's only attempt loses its nonce to another operator transaction:
    (invoice id, refund operation id, the abandoned attempt's hash, the nonce-taking transaction's hash). The watcher
    ends it as ``needs_owner`` ``NONCE_TAKEN_ELSEWHERE_AFTER`` (5 min) after the attempt."""
    operator = Account.from_key(DEV_PRIVATE_KEYS[0])
    operator_balance = await context.chain.read_native_balance(operator.address)
    # A float too small for the refund holds it as waiting_for_float until the race is set up.
    await context.chain.call("anvil_setBalance", operator.address, hex(2 * NATIVE_UNIT_WEI))
    invoice = await context.api.create_invoice(
        amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=context.operator_destination_address,
        note=note,
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    try:
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer.address, to=str(invoice["deposit_address"]),
                             value_wei=40 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        await context.api.wait_for_invoice(
            invoice_id, description="swept, refund waiting for float",
            condition=lambda current: context.api.is_last_sweep_final(current)
            and [refund["status"] for refund in current["refunds"]] == ["waiting_for_float"],
        )  # fmt: skip
        await context.chain.pause_mining()
    finally:
        await context.chain.call("anvil_setBalance", operator.address, hex(operator_balance))
    try:
        deadline = time.monotonic() + 30
        attempt_row = ""
        while not attempt_row:
            CHECKS.require(time.monotonic() < deadline, message="the watcher signed no refund attempt in 30 s")
            await asyncio.sleep(0.5)
            attempt_row = await context.database.run_sql(
                "SELECT o.id, o.nonce, a.transaction_hash FROM outgoing_operations o JOIN outgoing_attempts a ON "
                f"a.operation_id = o.id WHERE o.invoice_id = '{invoice_id}' AND o.kind = 'refund' ORDER BY a.id LIMIT 1",
            )
        operation_id, nonce_text, attempt_hash = attempt_row.split("|")
        # The operator key used elsewhere at the same nonce, with fees no bump reaches: the attempt is abandoned. The
        # same nonce, so the key's nonce never passes what the allocator handed out and the key is not frozen.
        latest_block = await context.chain.call("eth_getBlockByNumber", "latest", False)
        base_fee = int(latest_block["baseFeePerGas"], 16) if isinstance(latest_block, dict) else 0
        tip = 2_000 * 10**9
        taking = operator.sign_transaction({
            "type": 2, "chainId": FORK_CHAIN_ID, "nonce": int(nonce_text), "to": Account.create().address, "value": 0,
            "gas": 21_000, "maxPriorityFeePerGas": tip, "maxFeePerGas": 4 * base_fee + tip,
        })  # fmt: skip
        taking_hash = str(
            await context.chain.call("eth_sendRawTransaction", "0x" + taking.raw_transaction.hex().removeprefix("0x"))
        )
        await context.chain.call("evm_mine")
    finally:
        await context.chain.resume_mining()
    CHECKS.require(
        (await context.chain.wait_for_receipt(taking_hash))["status"] == "0x1",
        message="the nonce-taking transaction failed",
    )
    CHECKS.require(
        await context.chain.call("eth_getTransactionReceipt", attempt_hash) is None,
        message="the abandoned refund attempt mined",
    )
    return invoice_id, operation_id, attempt_hash, taking_hash


async def scenario_refund_attempt_abandoned(context: ForkStack) -> dict[str, object]:
    """The automatic refund's attempt loses its nonce to another operator transaction: ``needs_owner`` with the amount
    reserved and no endless bumps, the operator's ``mark-paid`` refuses the wrong transaction, ``mark-unpaid`` refuses
    no proof and the attempt's own hash and frees it with ``--nonce-taken-by`` the nonce-taking transaction,
    no automatic second refund follows, and the payer's signed request pays it."""
    payer = HARNESS_ACCOUNTS[7]
    invoice_id, operation_id, attempt_hash, taking_hash = await abandon_automatic_refund_attempt(
        context, payer=payer, note="e2e abandoned refund attempt"
    )
    # The watcher waits NONCE_TAKEN_ELSEWHERE_AFTER (5 min) from its newest attempt before it decides.
    invoice = await context.api.wait_for_invoice(
        invoice_id,
        description="needs_owner",
        condition=lambda current: current["refunds"][-1]["status"] == "needs_owner",
        timeout_seconds=420,
    )
    CHECKS.require(
        not invoice["refund_offer"]["is_available"],
        message=f"needs_owner must keep the amount reserved: {invoice['refund_offer']}",
    )
    attempt_count = int(
        await context.database.run_sql(f"SELECT count(*) FROM outgoing_attempts WHERE operation_id = {operation_id}")
    )
    CHECKS.require(attempt_count <= 3, message=f"{attempt_count} attempts: the watcher kept bumping a used nonce")
    await context.database.wait_for_account_events(invoice_id, expected_types={"refund.needs_owner"})
    mark_paid_code, mark_paid_output = await context.compose.run_operator_cli(
        "refunds", "mark-paid", operation_id, "--transaction-hash", taking_hash
    )
    CHECKS.require(
        mark_paid_code == 1 and "base units to" in mark_paid_output,
        message="mark-paid accepted a transaction that paid nobody",
    )
    # mark-unpaid needs positive proof that another transaction took the nonce (2026-10-09): no flag, or the
    # abandoned attempt's own hash, is refused; the nonce-taking transaction (finalized by now) is accepted.
    no_proof_code, no_proof_output = await context.compose.run_operator_cli("refunds", "mark-unpaid", operation_id)
    CHECKS.require(
        no_proof_code == 1 and "--nonce-taken-by" in no_proof_output,
        message=f"mark-unpaid without --nonce-taken-by was not refused: {no_proof_output[-400:]}",
    )
    own_attempt_code, own_attempt_output = await context.compose.run_operator_cli(
        "refunds", "mark-unpaid", operation_id, "--nonce-taken-by", attempt_hash
    )
    CHECKS.require(
        own_attempt_code == 1 and "own attempts" in own_attempt_output,
        message=f"mark-unpaid accepted the abandoned attempt as proof: {own_attempt_output[-400:]}",
    )
    mark_unpaid_code, mark_unpaid_output = await context.compose.run_operator_cli(
        "refunds", "mark-unpaid", operation_id, "--nonce-taken-by", taking_hash
    )
    CHECKS.require(
        mark_unpaid_code == 0 and "is now failed" in mark_unpaid_output,
        message=f"mark-unpaid: {mark_unpaid_output[-400:]}",
    )
    await asyncio.sleep(6)  # a few ticks: no automatic second refund to a sender that had one
    invoice = await context.api.read_invoice(invoice_id)
    CHECKS.require(
        len(invoice["refunds"]) == 1, message=f"an automatic second refund followed mark-unpaid: {invoice['refunds']}"
    )
    CHECKS.require(
        invoice["refund_offer"]["is_available"],
        message=f"the freed amount is not offered again: {invoice['refund_offer']}",
    )
    payer_balance_before = await context.chain.read_native_balance(payer.address)
    second_request = await request_signed_refund(context, invoice_id, payer=payer)
    CHECKS.require(
        second_request.status_code == 200,
        message=f"second refund request: {second_request.status_code} {second_request.text}",
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final refund", condition=context.api.is_last_refund_final
    )
    refunded_wei = await context.chain.read_native_balance(payer.address) - payer_balance_before
    CHECKS.require(
        refunded_wei == 38 * NATIVE_UNIT_WEI, message=f"payer got {refunded_wei} wei back, expected 38 {NATIVE_SYMBOL}"
    )
    CHECKS.require(
        invoice["refund_offer"]["unavailable_reason"] == "already_refunded",
        message=f"refund offer {invoice['refund_offer']}",
    )
    await context.database.wait_for_account_events(invoice_id, expected_types={"invoice.refunded"})
    return {"invoice_id": invoice_id, "abandoned_attempt": attempt_hash, "nonce_taken_by": taking_hash,
            "attempts_on_abandoned_operation": attempt_count, "refunded_wei": refunded_wei,
            "refunds": invoice["refunds"], "account_events": await context.database.read_account_event_types(invoice_id)}  # fmt: skip


async def scenario_refund_beyond_the_float_waits_while_sweeps_go_on(context: ForkStack) -> dict[str, object]:
    """An automatic refund larger than the operator float waits as ``waiting_for_float`` and a sweep made after it
    still goes out; topped up, the float pays the refund. (Its gas estimate's "insufficient funds" wedged every
    operation, 2026-10-09.)"""
    payer = HARNESS_ACCOUNTS[8]
    operator = DEV_ADDRESSES[0]
    operator_balance = await context.chain.read_native_balance(operator)
    await context.chain.call("anvil_setBalance", operator, hex(2 * NATIVE_UNIT_WEI))
    try:
        overpaid = await context.api.create_invoice(
            amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL],
            destination_address=context.operator_destination_address, note="e2e refund beyond the float",
        )  # fmt: skip
        overpaid_id = str(overpaid["id"])
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer.address, to=str(overpaid["deposit_address"]),
                             value_wei=40 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        await context.api.wait_for_invoice(
            overpaid_id, description="swept, refund waiting for float",
            condition=lambda current: context.api.is_last_sweep_final(current)
            and [refund["status"] for refund in current["refunds"]] == ["waiting_for_float"],
        )  # fmt: skip
        later = await context.api.create_invoice(
            amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=Account.create().address,
            note="e2e sweep after a refund beyond the float",
        )  # fmt: skip
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer.address, to=str(later["deposit_address"]),
                             value_wei=2 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        later = await context.api.wait_for_invoice(
            str(later["id"]), description="the later sweep", condition=context.api.is_last_sweep_final
        )
        payer_balance_before = await context.chain.read_native_balance(payer.address)
    finally:
        await context.chain.call("anvil_setBalance", operator, hex(operator_balance))
    overpaid = await context.api.wait_for_invoice(
        overpaid_id, description="final refund", condition=context.api.is_last_refund_final
    )
    refunded_wei = await context.chain.read_native_balance(payer.address) - payer_balance_before
    CHECKS.require(
        refunded_wei == 38 * NATIVE_UNIT_WEI, message=f"payer got {refunded_wei} wei back, expected 38 {NATIVE_SYMBOL}"
    )
    await context.database.wait_for_account_events(
        overpaid_id, expected_types={"refund.waiting_for_float", "invoice.refunded"}
    )
    return {"overpaid_invoice": overpaid_id, "later_invoice": later["id"], "refunds": overpaid["refunds"],
            "account_events": await context.database.read_account_event_types(overpaid_id)}  # fmt: skip


async def scenario_refund_to_an_eip7702_account(context: ForkStack) -> dict[str, object]:
    """The payer is an EIP-7702 account (code ``0xef0100`` + delegate): receiving POL runs code, so 21,000 gas reverts.
    The automatic refund must still arrive."""
    payer = HARNESS_ACCOUNTS[9]
    delegate = Account.create().address
    await context.chain.call("anvil_setCode", delegate, "0x00")  # STOP: accepts any call with value
    await context.chain.call("anvil_setCode", payer.address, "0xef0100" + delegate.removeprefix("0x").lower())
    invoice = await context.api.create_invoice(
        amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=context.operator_destination_address,
        note="e2e refund to an EIP-7702 account",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer.address, to=str(invoice["deposit_address"]),
                         value_wei=40 * NATIVE_UNIT_WEI),
    )  # fmt: skip
    payer_balance_before = await context.chain.read_native_balance(payer.address)
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final refund", condition=context.api.is_last_refund_final
    )
    refunded_wei = await context.chain.read_native_balance(payer.address) - payer_balance_before
    CHECKS.require(
        refunded_wei == 38 * NATIVE_UNIT_WEI, message=f"payer got {refunded_wei} wei back, expected 38 {NATIVE_SYMBOL}"
    )
    gas_limit = await context.database.run_sql(
        "SELECT a.gas_limit FROM outgoing_attempts a JOIN outgoing_operations o ON o.id = a.operation_id "
        f"WHERE o.invoice_id = '{invoice_id}' AND o.kind = 'refund' ORDER BY a.id DESC LIMIT 1",
    )  # fmt: skip
    return {"invoice_id": invoice_id, "refunds": invoice["refunds"], "refund_gas_limit": gas_limit.strip()}


async def scenario_operator_out_of_gas_sweep_waits(context: ForkStack) -> dict[str, object]:
    """The operator cannot pay a sweep's gas: the sweep waits (no failure, no ``is_sweep_blocked``) and goes out once the
    operator has gas again."""
    payer = HARNESS_ACCOUNTS[10]
    # Every key a sweep may go to: the sweepers, and the refund key they fall back to.
    operator_balances = {
        address: await context.chain.read_native_balance(address)
        for address in [DEV_ADDRESSES[0], *(account.address for account in context.accounts.sweepers)]
    }
    for address in operator_balances:
        await context.chain.call("anvil_setBalance", address, hex(10**12))
    try:
        invoice = await context.api.create_invoice(
            amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=Account.create().address,
            note="e2e operator out of gas",
        )  # fmt: skip
        invoice_id = str(invoice["id"])
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer.address, to=str(invoice["deposit_address"]),
                             value_wei=2 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        invoice = await context.api.wait_for_invoice(
            invoice_id, description="paid", condition=lambda current: current["status"] == "paid"
        )
        await asyncio.sleep(20)  # ten ticks without gas
        invoice = await context.api.read_invoice(invoice_id)
        CHECKS.require(not invoice["is_sweep_blocked"], message="a sweep without gas blocked the invoice")
        # A node's estimate skips the gas balance check, so the attempt is signed and stored ("broadcast"); the
        # send is refused and retried each pass. Nothing is mined and nothing fails.
        CHECKS.require(
            all(
                sweep["status"] in {"pending", "broadcast"} and sweep["transaction_hash"] is None
                for sweep in invoice["sweeps"]
            ),
            message=f"sweeps without gas: {invoice['sweeps']}",
        )
    finally:
        for address, balance in operator_balances.items():
            await context.chain.call("anvil_setBalance", address, hex(balance))
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    return {"invoice_id": invoice_id, "sweeps": invoice["sweeps"]}


async def scenario_underpaid_refund_only_after_the_payment_window(context: ForkStack) -> dict[str, object]:
    """Underpaid: no refund while the payment window is open (top-ups only); after it, the sender's signed request
    pays it back once, a replay and a wrong signer are refused, and the deposit goes to the destination."""
    payer = HARNESS_ACCOUNTS[11]
    destination = context.operator_destination_address
    destination_balance_before = await context.chain.read_native_balance(destination)
    invoice = await context.api.create_invoice(
        amount="40", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=destination,
        note="e2e underpaid refund after the window",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer.address, to=str(invoice["deposit_address"]),
                         value_wei=20 * NATIVE_UNIT_WEI),
    )  # fmt: skip
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
    )
    CHECKS.require(
        invoice["refund_offer"]["unavailable_reason"] == "payment_window_open",
        message=f"refund offer {invoice['refund_offer']}",
    )
    early_reply = await context.http_client.post(f"{API_URL}/public/invoices/{invoice_id}/refund-offers")
    CHECKS.require(
        early_reply.status_code >= 400,
        message=f"a refund-offers call inside the payment window got {early_reply.status_code}",
    )
    # The fork cannot wait out a real window; the window ends in the database instead.
    await context.database.run_sql(
        f"UPDATE invoices SET expires_at = now() - interval '1 second' WHERE id = '{invoice_id}'"
    )
    offer_reply = await context.http_client.post(f"{API_URL}/public/invoices/{invoice_id}/refund-offers")
    CHECKS.require(
        offer_reply.status_code == 200,
        message=f"refund-offers after the window: {offer_reply.status_code} {offer_reply.text}",
    )
    offer = next(item for item in offer_reply.json()["items"] if item["to_address"] == payer.address)
    wrong_signature = Account.sign_message(
        encode_defunct(text=offer["message"]), private_key=Account.create().key
    ).signature
    wrong_reply = await context.http_client.post(
        f"{API_URL}/public/invoices/{invoice_id}/refund-requests",
        json={"nonce": offer["nonce"], "signature": "0x" + wrong_signature.hex().removeprefix("0x")},
    )
    CHECKS.require(wrong_reply.status_code == 400, message=f"a wrong signer got {wrong_reply.status_code}")
    payer_balance_before = await context.chain.read_native_balance(payer.address)
    signature = Account.sign_message(encode_defunct(text=offer["message"]), private_key=payer.key).signature
    request_body = {"nonce": offer["nonce"], "signature": "0x" + signature.hex().removeprefix("0x")}
    refund_reply = await context.http_client.post(
        f"{API_URL}/public/invoices/{invoice_id}/refund-requests", json=request_body
    )
    CHECKS.require(
        refund_reply.status_code == 200, message=f"refund-requests: {refund_reply.status_code} {refund_reply.text}"
    )
    replay_reply = await context.http_client.post(
        f"{API_URL}/public/invoices/{invoice_id}/refund-requests", json=request_body
    )
    CHECKS.require(replay_reply.status_code >= 400, message=f"a replayed refund request got {replay_reply.status_code}")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final refund and sweep",
        condition=lambda current: context.api.is_last_refund_final(current) and context.api.is_last_sweep_final(current),
    )  # fmt: skip
    refunded_wei = await context.chain.read_native_balance(payer.address) - payer_balance_before
    CHECKS.require(
        refunded_wei == 20 * NATIVE_UNIT_WEI, message=f"payer got {refunded_wei} wei back, expected 20 {NATIVE_SYMBOL}"
    )
    destination_balance = await context.chain.read_native_balance(destination) - destination_balance_before
    CHECKS.require(
        destination_balance == 20 * NATIVE_UNIT_WEI,
        message=f"destination got {destination_balance} wei, expected 20 {NATIVE_SYMBOL}",
    )
    return {"invoice_id": invoice_id, "status": invoice["status"], "refunds": invoice["refunds"],
            "replay_status": replay_reply.status_code, "wrong_signer_status": wrong_reply.status_code}  # fmt: skip


async def scenario_three_inputs_then_the_rest_refunded(context: ForkStack) -> dict[str, object]:
    """One address pays in three parts until past the amount (several inputs
    count until the amount is reached, then the rest goes back by itself once final): underpaid, underpaid, overpaid; the excess of the
    last input goes back by itself and the destination gets everything paid."""
    payer = HARNESS_ACCOUNTS[12]
    destination = context.operator_destination_address
    destination_balance_before = await context.chain.read_native_balance(destination)
    invoice = await context.api.create_invoice(
        amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=destination,
        note="e2e three inputs then the rest refunded",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    deposit = str(invoice["deposit_address"])
    statuses: list[str] = []
    for input_wei, expected_status in [
        (NATIVE_UNIT_WEI, "underpaid"), (NATIVE_UNIT_WEI // 2, "underpaid"), (NATIVE_UNIT_WEI // 2 + 20 * NATIVE_UNIT_WEI, "overpaid")
    ]:  # fmt: skip
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer.address, to=deposit, value_wei=input_wei),
        )
        payer_balance_after_input = await context.chain.read_native_balance(payer.address)
        invoice = await context.api.wait_for_invoice(
            invoice_id, description=expected_status,
            condition=lambda current, wanted=expected_status: current["status"] == wanted,
        )  # fmt: skip
        statuses.append(str(invoice["status"]))
    CHECKS.require(len(invoice["payments"]) == 3, message=f"payments {invoice['payments']}")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep and refund",
        condition=lambda current: context.api.is_last_sweep_final(current) and context.api.is_last_refund_final(current),
    )  # fmt: skip
    refunded_wei = await context.chain.read_native_balance(payer.address) - payer_balance_after_input
    CHECKS.require(
        refunded_wei == 20 * NATIVE_UNIT_WEI, message=f"payer got {refunded_wei} wei back, expected 20 {NATIVE_SYMBOL}"
    )
    CHECKS.require(
        len(invoice["refunds"]) == 1 and invoice["refunds"][0]["amount"] == "20",
        message=f"refunds {invoice['refunds']}",
    )
    destination_balance = await context.chain.read_native_balance(destination) - destination_balance_before
    CHECKS.require(
        destination_balance == 22 * NATIVE_UNIT_WEI,
        message=f"destination got {destination_balance} wei, expected 22 {NATIVE_SYMBOL}",
    )
    return {"invoice_id": invoice_id, "statuses": statuses, "refunds": invoice["refunds"], "refunded_wei": refunded_wei,
            "destination_wei": destination_balance}  # fmt: skip


async def scenario_accept_partial_after_a_third_party_sweep(context: ForkStack) -> dict[str, object]:
    """Underpaid, then a third party sweeps the deposit (anyone may run the factory's sweep): accept-partial-payment must
    not pay for a sweep of an empty deposit, and the invoice closes as paid (2026-10-09, seen live)."""
    payer = HARNESS_ACCOUNTS[13]
    destination = Account.create().address
    invoice = await context.api.create_invoice(
        amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=destination,
        note="e2e accept-partial after a third-party sweep",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer.address, to=str(invoice["deposit_address"]),
                         value_wei=NATIVE_UNIT_WEI),
    )  # fmt: skip
    await context.api.wait_for_invoice(
        invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
    )
    invoice_salt = bytes.fromhex(
        await context.database.run_sql(f"select encode(invoice_salt, 'hex') from invoices where id = '{invoice_id}'")
    )
    sweep_data = "0x" + keccak(text="sweepToDestination(bytes32,address,address[])")[:4].hex()
    sweep_data += encode(["bytes32", "address", "address[]"], [invoice_salt, destination, []]).hex()
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer.address, to=context.factory_addresses[FORK_CHAIN_KEY], data=sweep_data,
                         gas=400_000),
    )  # fmt: skip
    await asyncio.sleep(6)  # a few ticks: the watcher reads the emptied deposit
    reply = await context.http_client.post(
        f"{API_URL}/invoices/{invoice_id}/accept-partial-payment", headers=context.api.account_headers
    )
    CHECKS.require(reply.status_code == 200, message=f"accept-partial-payment: {reply.status_code} {reply.text}")
    await asyncio.sleep(6)
    operations = int(
        await context.database.run_sql(f"SELECT count(*) FROM outgoing_operations WHERE invoice_id = '{invoice_id}'")
    )
    CHECKS.require(operations == 0, message=f"{operations} operations for an empty deposit")
    closed = await context.database.run_sql(f"SELECT closed_at IS NOT NULL FROM invoices WHERE id = '{invoice_id}'")
    invoice = await context.api.read_invoice(invoice_id)
    CHECKS.require(
        invoice["status"] == "paid" and closed == "t", message=f"status {invoice['status']}, closed {closed}"
    )
    CHECKS.require(
        await context.chain.read_native_balance(destination) == NATIVE_UNIT_WEI,
        message=f"the destination lacks the 1 {NATIVE_SYMBOL}",
    )
    return {"invoice_id": invoice_id, "status": invoice["status"], "operations": operations}


async def scenario_paid_inside_the_quote_final_after_it(context: ForkStack) -> dict[str, object]:
    """Mined while the quote is live, final after it lapsed: valued at the quote (the payment's block time), not the
    feed at the finalized head's time (2026-10-09). The fork's feeds never move, so the quote's POL price is doubled
    and its amount halved in the database: at the quote that pays the invoice, at the feed it is half short.
    The fork's clock falls behind the real one (69 s seen late in a long run), so the quote is backdated an hour:
    otherwise the payment's block could be older than the quote."""
    payer = HARNESS_ACCOUNTS[14].address
    invoice = await context.api.create_invoice(
        amount="2", currency="USD", asset_symbols=[NATIVE_SYMBOL], destination_address=Account.create().address,
        note="e2e paid inside the quote",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    halved_amount_due_wei = -(-context.chain.to_base_units(str(invoice["amount_due"]), decimals=18) // 2)
    await context.database.run_sql(
        f"UPDATE price_quotes SET asset_price_usd = asset_price_usd * 2, amount_base_units = {halved_amount_due_wei}, "
        f"created_at = now() - interval '1 hour' WHERE invoice_id = '{invoice_id}'",
    )
    await context.database.run_sql(
        f"UPDATE invoices SET amount_due_base_units = {halved_amount_due_wei} WHERE id = '{invoice_id}'"
    )
    await context.chain.pause_mining()
    try:
        payment_hash = await context.chain.send_transaction(
            sender=payer, to=str(invoice["deposit_address"]), value_wei=halved_amount_due_wei
        )
        await context.chain.call("evm_mine")
        receipt = await context.chain.wait_for_receipt(payment_hash)
        payment_block = await context.chain.call("eth_getBlockByNumber", receipt["blockNumber"], False)
        payment_block_timestamp = int(str(payment_block["timestamp"]), 16) if isinstance(payment_block, dict) else 0
        CHECKS.require(payment_block_timestamp > 0, message=f"no block {receipt['blockNumber']}")
        # The quote lapses one second after the payment's block, before that block can be final.
        await context.database.run_sql(
            f"UPDATE price_quotes SET expires_at = to_timestamp({payment_block_timestamp + 1}) "
            f"WHERE invoice_id = '{invoice_id}'",
        )
        await asyncio.sleep(max(0.0, payment_block_timestamp + 2 - time.time()))
    finally:
        await context.chain.resume_mining()
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="credited",
        condition=lambda current: current["status"] in {"paid", "underpaid", "overpaid"},
    )  # fmt: skip
    CHECKS.require(
        invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid (credited at the quote)"
    )
    stored_timestamp = await context.database.run_sql(
        f"SELECT block_timestamp FROM invoice_payments WHERE invoice_id = '{invoice_id}'"
    )
    CHECKS.require(
        stored_timestamp == str(payment_block_timestamp),
        message=f"payment row block_timestamp {stored_timestamp}, expected {payment_block_timestamp}",
    )
    account_event_types = await context.database.wait_for_account_events(invoice_id, expected_types={"invoice.paid"})
    return {"invoice_id": invoice_id, "status": invoice["status"], "payment_block_timestamp": payment_block_timestamp,
            "paid_wei": halved_amount_due_wei, "account_events": account_event_types}  # fmt: skip


def find_transfer_log_index(receipt: object, *, recipient: str) -> int:
    """The log index of the USDC Transfer to ``recipient`` in a receipt."""
    transfer_topic = "0x" + keccak(text="Transfer(address,address,uint256)").hex()
    recipient_topic = "0x" + "0" * 24 + recipient.lower().removeprefix("0x")
    logs = receipt["logs"] if isinstance(receipt, dict) else []
    for entry in logs:
        if entry["address"].lower() == USDC_ADDRESS.lower() and entry["topics"][:1] + entry["topics"][2:3] == [
            transfer_topic,
            recipient_topic,
        ]:
            return int(entry["logIndex"], 16)
    raise AssertionError(f"no USDC Transfer to {recipient} in the receipt")


async def scenario_token_payment_reorged_to_another_log_index(context: ForkStack) -> dict[str, object]:
    """A USDC payment seen at ``latest``, then re-mined by a reorg in the replacing block behind another USDC
    transfer, so its log index changes: it ends as one final row at its canonical block and log index, credited
    once (2026-10-09)."""
    payer = HARNESS_ACCOUNTS[15].address
    other_sender = HARNESS_ACCOUNTS[16].address
    invoice = await context.api.create_invoice(
        amount="5", currency="USDC", asset_symbols=["USDC"], destination_address=Account.create().address,
        note="e2e token payment reorged to another log index",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    deposit_address = str(invoice["deposit_address"])
    amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
    await context.chain.fund_with_usdc(payer, base_units=amount_base_units)
    await context.chain.fund_with_usdc(other_sender, base_units=USDC_BASE_UNITS)
    await context.chain.pause_mining()
    try:
        payment_raw = await context.chain.sign_local_transaction(
            sender=payer, to=USDC_ADDRESS,
            data=context.chain.build_erc20_transfer_data(deposit_address, base_units=amount_base_units),
        )  # fmt: skip
        # Signed now, mined only in the replacing block, ahead of the payment.
        other_raw = await context.chain.sign_local_transaction(
            sender=other_sender, to=USDC_ADDRESS,
            data=context.chain.build_erc20_transfer_data(Account.create().address, base_units=USDC_BASE_UNITS),
        )  # fmt: skip
        payment_hash = str(await context.chain.call("eth_sendRawTransaction", payment_raw))
        await context.chain.call("evm_mine")
        original_receipt = await context.chain.call("eth_getTransactionReceipt", payment_hash)
        original_log_index = find_transfer_log_index(original_receipt, recipient=deposit_address)
        await context.api.wait_for_invoice(
            invoice_id, description="confirming with the payment row",
            condition=lambda current: current["status"] == "confirming" and bool(current["payments"]),
        )  # fmt: skip
        await context.chain.call("anvil_reorg", 1, [[other_raw, 0], [payment_raw, 0]])
    finally:
        await context.chain.resume_mining()
    canonical_receipt = await context.chain.call("eth_getTransactionReceipt", payment_hash)
    CHECKS.require(isinstance(canonical_receipt, dict), message="the replayed payment has no receipt")
    canonical_log_index = find_transfer_log_index(canonical_receipt, recipient=deposit_address)
    CHECKS.require(
        canonical_log_index != original_log_index,
        message=f"the reorg kept log index {original_log_index}; the scenario did not move the payment",
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    rows = (
        await context.database.run_sql(
            "SELECT log_index || ' ' || block_hash || ' ' || final FROM invoice_payments "
            f"WHERE invoice_id = '{invoice_id}' ORDER BY id",
        )
    ).splitlines()
    expected_row = f"{canonical_log_index} {canonical_receipt['blockHash']} true"
    CHECKS.require(rows == [expected_row], message=f"payment rows {rows}, expected only [{expected_row}]")
    CHECKS.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
    CHECKS.require(
        context.chain.to_base_units(str(invoice["amount_received"]), decimals=6) == amount_base_units,
        message=f"received {invoice['amount_received']}, expected {invoice['amount_due']} once",
    )
    return {"invoice_id": invoice_id, "payment": payment_hash, "original_log_index": original_log_index,
            "canonical_log_index": canonical_log_index, "rows": rows}  # fmt: skip


# The fork chain's native/USD Chainlink feed (ForkChain.native_usd_feed_address); one feed reverting fails the whole price read.
# PUSH1 0 PUSH1 0 REVERT: every call to the feed reverts.
ALWAYS_REVERTING_CODE = "0x60006000fd"
# The price cache's 30 s lifetime (payments/price_quotes) plus a margin: after it no copy of a good price is left.
PRICE_CACHE_SECONDS = 35


async def read_watcher_log_records(context: ForkStack, *, operation: str) -> list[dict[str, object]]:
    """The watcher's JSON log records with that ``operation``."""
    output = await context.compose.run("logs", "--no-color", "--no-log-prefix", "watcher")
    records = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    return [record for record in records if record.get("operation") == operation]


async def count_refund_operations(context: ForkStack, invoice_id: str) -> int:
    statement = f"SELECT count(*) FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = 'refund'"  # noqa: S608
    return int(await context.database.run_sql(statement))


async def read_invoice_flag(context: ForkStack, invoice_id: str, *, condition: str) -> bool:
    return await context.database.run_sql(f"SELECT {condition} FROM invoices WHERE id = '{invoice_id}'") == "t"  # noqa: S608


async def scenario_refunds_wait_for_a_price_then_go_once(context: ForkStack) -> dict[str, object]:
    """A missing price defers an automatic refund, never drops it (2026-10-12, after a wrong-coin refund silently never
    fired): with the POL feed reverting, wrong-coin POL on a USDC invoice and a POL overpay go final with no refund
    and a WARNING deferral, and the overpaid deposit is swept and the invoice closed; with the feed back, the
    watcher's per-tick pass sends each back, exactly once."""
    stray_payer = HARNESS_ACCOUNTS[17].address
    overpay_payer = HARNESS_ACCOUNTS[18].address
    stray_invoice = await context.api.create_invoice(
        amount="1", currency="USD", asset_symbols=["USDC"], destination_address=context.operator_destination_address,
        note="e2e stray refund waits for a price",
    )  # fmt: skip
    overpay_invoice = await context.api.create_invoice(
        amount="1", currency="USD", asset_symbols=[NATIVE_SYMBOL], destination_address=context.operator_destination_address,
        note="e2e overpay refund waits for a price",
    )  # fmt: skip
    stray_invoice_id, overpay_invoice_id = str(stray_invoice["id"]), str(overpay_invoice["id"])
    # The fork's block times trail the wall clock, so the payment's block would predate its quote and no price at all
    # would credit it (a credit without a price waits too); start the quote earlier so the quote values it.
    await context.database.run_sql(
        f"UPDATE price_quotes SET created_at = now() - interval '10 minutes' WHERE invoice_id = '{overpay_invoice_id}'",  # noqa: S608
    )
    stray_wei = 20 * NATIVE_UNIT_WEI
    overpay_wei = context.chain.to_base_units(str(overpay_invoice["amount_due"]), decimals=18) + 20 * NATIVE_UNIT_WEI
    original_feed_code = str(await context.chain.call("eth_getCode", NATIVE_USD_FEED_ADDRESS, "latest"))
    await context.chain.call("anvil_setCode", NATIVE_USD_FEED_ADDRESS, ALWAYS_REVERTING_CODE)
    try:
        await asyncio.sleep(PRICE_CACHE_SECONDS)
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=stray_payer, to=str(stray_invoice["deposit_address"]),
                             value_wei=stray_wei),
        )  # fmt: skip
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=overpay_payer, to=str(overpay_invoice["deposit_address"]),
                             value_wei=overpay_wei),
        )  # fmt: skip
        await context.api.wait_for_invoice(
            stray_invoice_id, description="final stray payment",
            condition=lambda current: bool(current["stray_payments"])
            and all(stray["is_final"] for stray in current["stray_payments"]),  # ty: ignore[not-iterable]
        )  # fmt: skip
        await context.api.wait_for_invoice(
            overpay_invoice_id, description="overpaid and swept", condition=context.api.is_last_sweep_final
        )
        deadline = time.monotonic() + 30
        while not await read_invoice_flag(context, overpay_invoice_id, condition="closed_at IS NOT NULL"):
            CHECKS.require(time.monotonic() < deadline, message="the overpaid invoice did not close after its sweep")
            await asyncio.sleep(1)
        await asyncio.sleep(5)  # a few more ticks: nothing may fire while no price is readable
        stray_invoice = await context.api.read_invoice(stray_invoice_id)
        overpay_invoice = await context.api.read_invoice(overpay_invoice_id)
        CHECKS.require(
            overpay_invoice["status"] == "overpaid", message=f"status {overpay_invoice['status']}, expected overpaid"
        )
        for invoice_id in (stray_invoice_id, overpay_invoice_id):
            CHECKS.require(
                await count_refund_operations(context, invoice_id) == 0,
                message=f"{invoice_id}: a refund without a price",
            )
            CHECKS.require(
                await read_invoice_flag(context, invoice_id, condition="automatic_refund_deferred_since IS NOT NULL"),
                message=f"{invoice_id}: no deferral recorded",
            )
        stray_handling = stray_invoice["stray_payments"][0]["refund_handling"]  # ty: ignore[not-subscriptable]
        CHECKS.require(stray_handling == "automatic", message=f"stray refund_handling {stray_handling} without a price")
        offer_reason = overpay_invoice["refund_offer"]["unavailable_reason"]  # ty: ignore[not-subscriptable]
        CHECKS.require(
            offer_reason == "refund_in_progress",
            message=f"overpay refund_offer.unavailable_reason {offer_reason} without a price",
        )
        warned_invoice_ids = {
            record["invoice_id"]
            for record in await read_watcher_log_records(context, operation="invoice_auto_refund_deferred")
            if record.get("level") == "WARNING"
        }
        CHECKS.require(
            {stray_invoice_id, overpay_invoice_id} <= warned_invoice_ids,
            message=f"no WARNING deferral logged for both invoices; warned for {warned_invoice_ids}",
        )
    finally:
        await context.chain.call("anvil_setCode", NATIVE_USD_FEED_ADDRESS, original_feed_code)
    stray_payer_balance = await context.chain.read_native_balance(stray_payer)
    overpay_payer_balance = await context.chain.read_native_balance(overpay_payer)
    stray_invoice = await context.api.wait_for_invoice(
        stray_invoice_id, description="final stray refund", condition=context.api.is_last_refund_final
    )
    overpay_invoice = await context.api.wait_for_invoice(
        overpay_invoice_id, description="final overpay refund", condition=context.api.is_last_refund_final
    )
    await asyncio.sleep(5)  # a few more ticks: the per-tick pass must not send a second refund
    stray_refunded_wei = await context.chain.read_native_balance(stray_payer) - stray_payer_balance
    overpay_refunded_wei = await context.chain.read_native_balance(overpay_payer) - overpay_payer_balance
    CHECKS.require(
        stray_refunded_wei == stray_wei, message=f"stray payer got {stray_refunded_wei} wei back, expected {stray_wei}"
    )
    overpay_refund_wei = context.chain.to_base_units(str(overpay_invoice["refunds"][0]["amount"]), decimals=18)  # ty: ignore[not-subscriptable]
    CHECKS.require(
        overpay_refunded_wei == overpay_refund_wei and 19 * NATIVE_UNIT_WEI < overpay_refund_wei < 21 * NATIVE_UNIT_WEI,
        message=f"overpay payer got {overpay_refunded_wei} wei back, the refund says {overpay_refund_wei}",
    )
    for invoice_id in (stray_invoice_id, overpay_invoice_id):
        CHECKS.require(
            await count_refund_operations(context, invoice_id) == 1, message=f"{invoice_id}: not exactly one refund"
        )
        CHECKS.require(
            await read_invoice_flag(context, invoice_id, condition="automatic_refund_deferred_since IS NULL"),
            message=f"{invoice_id}: still marked deferred after its refund",
        )
    decided_records = [
        record
        for record in await read_watcher_log_records(context, operation="invoice_auto_refund_deferred")
        if record.get("level") == "INFO"
    ]
    return {"stray_invoice": stray_invoice_id, "overpay_invoice": overpay_invoice_id,
            "stray_refunded_wei": stray_refunded_wei, "overpay_refunded_wei": overpay_refunded_wei,
            "stray_refunds": stray_invoice["refunds"], "overpay_refunds": overpay_invoice["refunds"],
            "decided_after_deferral": decided_records}  # fmt: skip


async def run_watcher_compose_command(context: ForkStack, command: str) -> None:
    await context.compose.run(command, "watcher")


async def scenario_stray_payment_past_the_block_scan_then_attributed(context: ForkStack) -> dict[str, object]:
    """Native money the watcher's block scan cannot reach (it reads at most 200 blocks back) is recorded with no sender
    and handed to the owner (`owner_settles`, "Needs you" on /activity), never silently kept; once the operator
    proves its transaction the row is attributed and the per-sender refund goes out once (2026-10-12)."""
    payer = HARNESS_ACCOUNTS[19].address
    invoice = await context.api.create_invoice(
        amount="1", currency="USD", asset_symbols=["USDC"], destination_address=context.operator_destination_address,
        note="e2e stray payment past the block scan",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    stray_wei = 20 * NATIVE_UNIT_WEI
    await asyncio.sleep(3)  # the watcher reads the new deposit once before it stops
    await run_watcher_compose_command(context, "stop")
    try:
        transaction_hash = await context.chain.send_transaction(
            sender=payer, to=str(invoice["deposit_address"]), value_wei=stray_wei
        )
        await context.chain.wait_for_receipt(transaction_hash)
        await context.chain.call("anvil_mine", hex(NATIVE_ATTRIBUTION_WINDOW_BLOCKS + 100))
    finally:
        await run_watcher_compose_command(context, "start")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="a final stray row",
        condition=lambda current: bool(current["stray_payments"])
        and all(stray["is_final"] for stray in current["stray_payments"]),  # ty: ignore[not-iterable]
    )  # fmt: skip
    stray_rows = list(invoice["stray_payments"])  # ty: ignore[invalid-argument-type]
    CHECKS.require(
        len(stray_rows) == 1
        and stray_rows[0]["from_address"] is None
        and stray_rows[0]["refund_handling"] == "owner_settles",
        message=f"stray rows {stray_rows}, expected one with no sender for the owner",
    )
    await context.database.wait_for_account_events(invoice_id, expected_types={"invoice.stray_payment"})
    await asyncio.sleep(5)  # a few more ticks: nothing goes to an unknown sender
    CHECKS.require(await count_refund_operations(context, invoice_id) == 0, message="a refund for money with no sender")
    # Read before the command: the refund it queues can be final by the time it returns.
    payer_balance = await context.chain.read_native_balance(payer)
    exit_code, output = await context.compose.run_operator_cli(
        "record-stray-payment-from-transaction", transaction_hash, "--chain", FORK_CHAIN_KEY
    )
    CHECKS.require(exit_code == 0, message=f"record-stray-payment-from-transaction exited {exit_code}: {output[-500:]}")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final stray refund", condition=context.api.is_last_refund_final
    )
    await asyncio.sleep(5)  # a few more ticks: no second refund
    stray_rows = list((await context.api.read_invoice(invoice_id))["stray_payments"])  # ty: ignore[invalid-argument-type]
    CHECKS.require(
        len(stray_rows) == 1 and stray_rows[0]["from_address"] == payer and stray_rows[0]["transaction_hash"] == transaction_hash
        and stray_rows[0]["refund_handling"] == "automatic",
        message=f"stray rows {stray_rows}, expected only the attributed one",
    )  # fmt: skip
    refunded_wei = await context.chain.read_native_balance(payer) - payer_balance
    CHECKS.require(refunded_wei == stray_wei, message=f"payer got {refunded_wei} wei back, expected {stray_wei}")
    CHECKS.require(await count_refund_operations(context, invoice_id) == 1, message="not exactly one refund")
    return {"invoice_id": invoice_id, "transaction_hash": transaction_hash, "stray_rows": stray_rows,
            "refunds": invoice["refunds"], "refunded_wei": refunded_wei}  # fmt: skip


async def count_operator_alerts(context: ForkStack, *, alert_kind: str, invoice_id: str) -> int:
    statement = (
        "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL "  # noqa: S608
        f"AND data->>'kind' = '{alert_kind}' AND data->>'invoice_id' = '{invoice_id}'"
    )
    return int(await context.database.run_sql(statement))


async def wait_for_operator_alert_by_problem_key(
    context: ForkStack, problem_key: str, *, timeout_seconds: float
) -> float:
    """Seconds until an ``operator.alert`` with ``problem_key`` is recorded on the operator account."""
    statement = (
        "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL "  # noqa: S608
        f"AND data->>'problem_key' = '{problem_key}'"
    )
    started = time.monotonic()
    while int(await context.database.run_sql(statement)) == 0:
        CHECKS.require(time.monotonic() - started < timeout_seconds, message=f"no operator.alert {problem_key}")
        await asyncio.sleep(2)
    return round(time.monotonic() - started, 1)


async def read_watcher_health(context: ForkStack, container_id: str) -> str:
    return (
        await context.runner.run(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", container_id],
        )
    ).strip()


async def wait_for_watcher_health(
    context: ForkStack, container_id: str, *, status: str, timeout_seconds: float
) -> float:
    """Seconds until the watcher container's health is ``status``."""
    started = time.monotonic()
    while (current_status := await read_watcher_health(context, container_id)) != status:
        CHECKS.require(
            time.monotonic() - started < timeout_seconds, message=f"watcher health {current_status}, not {status}"
        )
        await asyncio.sleep(2)
    return round(time.monotonic() - started, 1)


async def scenario_reconcile_alerts_and_watcher_health(context: ForkStack) -> dict[str, object]:
    """The operator's safety net (2026-10-12). On a clean stack `reconcile` exits 0. A sweep that reverts (the
    destination rejects POL) leaves a paid invoice's money in its deposit with no sweep under way: `reconcile` exits 1
    naming it, and the watcher records one `operator.alert` (`sweep_failed`) on the operator's account, not repeated on
    its next check. Swept by hand, `reconcile` is clean again. A watcher whose process is frozen stops its heartbeat and
    its container turns unhealthy, then healthy once it ticks again. Runs first: later scenarios leave work behind."""
    exit_code, clean_output = await context.compose.run_operator_cli("reconcile", "--chain", FORK_CHAIN_KEY)
    CHECKS.require(exit_code == 0, message=f"reconcile on a clean stack exited {exit_code}: {clean_output[-1500:]}")
    destination = Account.create().address
    invoice = await context.api.create_invoice(
        amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=destination,
        note="e2e reconcile: a sweep that reverts",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    await context.chain.call("anvil_setCode", destination, ALWAYS_REVERTING_CODE)
    try:
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=HARNESS_ACCOUNTS[25].address,
                             to=str(invoice["deposit_address"]), value_wei=2 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        invoice = await context.api.wait_for_invoice(
            invoice_id, description="paid with its sweep blocked",
            condition=lambda current: current["status"] == "paid" and bool(current["is_sweep_blocked"]),
        )  # fmt: skip
        await context.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.paid", "invoice.sweep_failed"}
        )
        exit_code, flagged_output = await context.compose.run_operator_cli("reconcile", "--chain", FORK_CHAIN_KEY)
        CHECKS.require(exit_code == 1, message=f"reconcile with an unswept paid deposit exited {exit_code}")
        CHECKS.require(
            "== deposit_balances: 1 need attention" in flagged_output
            and f"sweep-invoice {invoice_id}" in flagged_output,
            message=f"reconcile did not name {invoice_id}: {flagged_output[-2000:]}",
        )
        # The watcher checks once a minute.
        deadline = time.monotonic() + 100
        while await count_operator_alerts(context, alert_kind="sweep_failed", invoice_id=invoice_id) == 0:
            CHECKS.require(time.monotonic() < deadline, message=f"no operator.alert sweep_failed for {invoice_id}")
            await asyncio.sleep(2)
        await asyncio.sleep(70)  # past the next check: a problem still open is not alerted again before its reminder
        alert_count = await count_operator_alerts(context, alert_kind="sweep_failed", invoice_id=invoice_id)
        CHECKS.require(alert_count == 1, message=f"{alert_count} sweep_failed alerts for {invoice_id}, expected 1")
    finally:
        await context.chain.call("anvil_setCode", destination, "0x")
    exit_code, sweep_output = await context.compose.run_operator_cli("sweep-invoice", invoice_id)
    CHECKS.require(exit_code == 0, message=f"sweep-invoice exited {exit_code}: {sweep_output[-500:]}")
    # The failed sweep stays listed (the API lists it after the final one), so look for any final sweep.
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep by hand, is_sweep_blocked cleared",
        condition=lambda current: not current["is_sweep_blocked"]
        and any(sweep["status"] == "final" for sweep in current["sweeps"]),  # ty: ignore[not-iterable]
    )  # fmt: skip
    exit_code, cleaned_output = await context.compose.run_operator_cli("reconcile", "--chain", FORK_CHAIN_KEY)
    CHECKS.require(
        exit_code == 0, message=f"reconcile after the sweep by hand exited {exit_code}: {cleaned_output[-1500:]}"
    )
    container_id = (await context.compose.run("ps", "-q", "watcher")).strip()
    process_id = (
        await context.runner.run(
            ["docker", "inspect", "--format", "{{.State.Pid}}", container_id],
        )
    ).strip()
    CHECKS.require(
        await read_watcher_health(context, container_id) == "healthy",
        message="the watcher was not healthy before the freeze",
    )
    await context.runner.run(["kill", "-STOP", process_id])
    try:
        seconds_to_unhealthy = await wait_for_watcher_health(
            context, container_id, status="unhealthy", timeout_seconds=180
        )
    finally:
        await context.runner.run(["kill", "-CONT", process_id])
    seconds_to_healthy = await wait_for_watcher_health(context, container_id, status="healthy", timeout_seconds=60)
    return {"invoice_id": invoice_id, "sweeps": invoice["sweeps"], "alert_count": alert_count,
            "flagged_reconcile": flagged_output[-2500:], "seconds_to_unhealthy": seconds_to_unhealthy,
            "seconds_to_healthy": seconds_to_healthy}  # fmt: skip


async def call_usdc_blacklister(context: ForkStack, function_signature: str, blacklisted_address: str) -> None:
    """``blacklist`` or ``unBlacklist`` an address on Polygon's USDC, as its blacklister (impersonated on the fork):
    Circle's FiatToken ``transfer`` is ``notBlacklisted(msg.sender)`` and ``notBlacklisted(to)``
    (https://github.com/circlefin/stablecoin-evm, ``contracts/v1/FiatTokenV1.sol``, ``Blacklistable.sol``)."""
    blacklister_reply = await context.chain.call(
        "eth_call", {"to": USDC_ADDRESS, "data": "0x" + keccak(text="blacklister()")[:4].hex()},
        "latest",
    )  # fmt: skip
    blacklister_address = "0x" + str(blacklister_reply)[-40:]
    await context.chain.call("anvil_impersonateAccount", blacklister_address)
    await context.chain.call("anvil_setBalance", blacklister_address, hex(NATIVE_UNIT_WEI))
    call_data = "0x" + (keccak(text=function_signature)[:4] + encode(["address"], [blacklisted_address])).hex()
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=blacklister_address, to=USDC_ADDRESS, data=call_data),
    )


def count_sweeps(invoice: dict[str, object], *, status: str, asset_symbol: str | None = None) -> int:
    sweeps = invoice["sweeps"]
    CHECKS.require(isinstance(sweeps, list), message=f"sweeps is {sweeps!r}")
    return sum(
        1
        for sweep in sweeps  # ty: ignore[not-iterable]
        if sweep["status"] == status and (asset_symbol is None or sweep["asset_symbol"] == asset_symbol)
    )


async def scenario_frozen_token_skipped_by_hand(context: ForkStack) -> dict[str, object]:
    """A frozen token holds up a whole deposit (2026-10-13): USDC blacklists the destination, so the sweep of a USDC
    invoice that also got 1 POL reverts and the invoice is ``is_sweep_blocked``. ``sweep-invoice --skip-token POL`` and
    ``--skip-token NOPE`` are refused; ``--skip-token USDC`` moves the POL and leaves the USDC, and the next sweep
    that lists USDC fails again, so the invoice is blocked again. Unblacklisted, a plain ``sweep-invoice`` moves the
    USDC and clears it."""
    destination = Account.create().address
    payer = FROZEN_TOKEN_SCENARIO_PAYER.address
    invoice = await context.api.create_invoice(
        amount="2", currency="USD", asset_symbols=["USDC"], destination_address=destination,
        note="e2e frozen token skipped by hand",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    deposit_address = str(invoice["deposit_address"])
    amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
    await call_usdc_blacklister(context, "blacklist(address)", destination)
    try:
        await context.chain.fund_with_usdc(payer, base_units=10 * USDC_BASE_UNITS)
        # One block for both, so no sweep moves the POL before the USDC is there to revert it.
        await context.chain.pause_mining()
        try:
            payment_hashes = [
                await context.chain.send_transaction(sender=payer, to=deposit_address, value_wei=NATIVE_UNIT_WEI),
                await context.chain.send_transaction(sender=payer, to=USDC_ADDRESS,
                                 data=context.chain.build_erc20_transfer_data(deposit_address, base_units=amount_base_units)),
            ]  # fmt: skip
        finally:
            await context.chain.resume_mining()
        for payment_hash in payment_hashes:
            await context.chain.wait_for_receipt(payment_hash)
        await context.api.wait_for_invoice(
            invoice_id, description="paid with its sweep blocked by the frozen destination",
            condition=lambda current: current["status"] == "paid" and bool(current["is_sweep_blocked"]),
        )  # fmt: skip
        native_exit_code, native_output = await context.compose.run_operator_cli(
            "sweep-invoice", invoice_id, "--skip-token", NATIVE_SYMBOL
        )
        CHECKS.require(
            native_exit_code == 1 and "native coin" in native_output,
            message=f"--skip-token {NATIVE_SYMBOL}: {native_output[-500:]}",
        )
        unknown_exit_code, unknown_output = await context.compose.run_operator_cli(
            "sweep-invoice", invoice_id, "--skip-token", "NOPE"
        )
        CHECKS.require(
            unknown_exit_code == 1 and "refused" in unknown_output,
            message=f"--skip-token NOPE: {unknown_output[-500:]}",
        )
        exit_code, skip_output = await context.compose.run_operator_cli(
            "sweep-invoice", invoice_id, "--skip-token", "usdc"
        )
        CHECKS.require(
            exit_code == 0, message=f"sweep-invoice --skip-token usdc exited {exit_code}: {skip_output[-500:]}"
        )
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while await context.chain.read_native_balance(destination) != NATIVE_UNIT_WEI:
            CHECKS.require(
                time.monotonic() < deadline, message=f"{invoice_id}: the {NATIVE_SYMBOL} never reached the destination"
            )
            await asyncio.sleep(2)
        CHECKS.require(
            await context.chain.read_usdc_balance(deposit_address) == amount_base_units,
            message=f"{invoice_id}: the skipped USDC left the deposit",
        )
        # The API lists final sweeps per asset first, then those under way, then the failed ones.
        reblocked_invoice = await context.api.wait_for_invoice(
            invoice_id, description="blocked again by the next sweep that lists USDC",
            condition=lambda current: bool(current["is_sweep_blocked"])
            and count_sweeps(current, status="final", asset_symbol=NATIVE_SYMBOL) == 1
            and count_sweeps(current, status="failed") == 2,
        )  # fmt: skip
    finally:
        await call_usdc_blacklister(context, "unBlacklist(address)", destination)
    exit_code, sweep_output = await context.compose.run_operator_cli("sweep-invoice", invoice_id)
    CHECKS.require(exit_code == 0, message=f"sweep-invoice exited {exit_code}: {sweep_output[-500:]}")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="the USDC swept by hand, is_sweep_blocked cleared",
        condition=lambda current: not current["is_sweep_blocked"]
        and count_sweeps(current, status="final", asset_symbol="USDC") == 1,
    )  # fmt: skip
    destination_usdc_base_units = await context.chain.read_usdc_balance(destination)
    CHECKS.require(
        destination_usdc_base_units == amount_base_units,
        message=f"destination holds {destination_usdc_base_units} USDC base units, expected {amount_base_units}",
    )
    # The USDC the skipped sweeps left was the invoice's own payment, never a late one (2026-10-13).
    CHECKS.require(
        not invoice["has_late_payment"], message=f"{invoice_id}: the skipped USDC was flagged as a late payment"
    )
    return {"invoice_id": invoice_id, "sweeps_while_frozen": reblocked_invoice["sweeps"], "sweeps": invoice["sweeps"],
            "destination_usdc_base_units": destination_usdc_base_units}  # fmt: skip


async def scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late(context: ForkStack) -> dict[str, object]:
    """The 2026-10-13 false late payment: a USDC invoice underpaid (and sent 1 POL besides) lapses, so it closes and
    its closing sweep reverts on the frozen destination (``is_sweep_blocked``). ``sweep-invoice --skip-token usdc``
    moves the POL; the credited USDC stays in the closed deposit, and the rescan asks for its sweep again (blocked
    again) without calling it a late payment."""
    destination = Account.create().address
    payer = LAPSED_FROZEN_TOKEN_SCENARIO_PAYER.address
    invoice = await context.api.create_invoice(
        amount="2", currency="USD", asset_symbols=["USDC"], destination_address=destination,
        note="e2e frozen token on a lapsed underpaid invoice", lifetime_seconds=300,
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    deposit_address = str(invoice["deposit_address"])
    underpaid_base_units = USDC_BASE_UNITS
    await call_usdc_blacklister(context, "blacklist(address)", destination)
    try:
        await context.chain.fund_with_usdc(payer, base_units=5 * USDC_BASE_UNITS)
        await context.chain.pause_mining()
        try:
            payment_hashes = [
                await context.chain.send_transaction(sender=payer, to=deposit_address, value_wei=NATIVE_UNIT_WEI),
                await context.chain.send_transaction(sender=payer, to=USDC_ADDRESS,
                                 data=context.chain.build_erc20_transfer_data(deposit_address, base_units=underpaid_base_units)),
            ]  # fmt: skip
        finally:
            await context.chain.resume_mining()
        for payment_hash in payment_hashes:
            await context.chain.wait_for_receipt(payment_hash)
        await context.api.wait_for_invoice(
            invoice_id, description="underpaid", condition=lambda current: current["status"] == "underpaid"
        )
        # An underpaid invoice closes at underpaid_open_until; move it (and the payment window) instead of waiting.
        await context.database.run_sql(
            "update invoices set expires_at = now() - interval '1 second', "
            f"underpaid_open_until = now() - interval '1 second' where id = '{invoice_id}'",
        )
        await context.api.wait_for_invoice(
            invoice_id, description="lapsed, its closing sweep blocked by the frozen destination",
            condition=lambda current: bool(current["is_sweep_blocked"]) and count_sweeps(current, status="failed") >= 1,
        )  # fmt: skip
        exit_code, skip_output = await context.compose.run_operator_cli(
            "sweep-invoice", invoice_id, "--skip-token", "usdc"
        )
        CHECKS.require(
            exit_code == 0, message=f"sweep-invoice --skip-token usdc exited {exit_code}: {skip_output[-500:]}"
        )
        failed_before_rescan = count_sweeps(
            await context.api.wait_for_invoice(
                invoice_id, description=f"the {NATIVE_SYMBOL} swept past the skipped USDC",
                condition=lambda current: count_sweeps(current, status="final", asset_symbol=NATIVE_SYMBOL) == 1,
            ),
            status="failed",
        )  # fmt: skip
        # The rescan finds the USDC on the closed invoice and asks for its sweep, which the frozen token fails again.
        rescanned_invoice = await context.api.wait_for_invoice(
            invoice_id, description="the rescan's sweep of the left USDC, blocked again",
            condition=lambda current: bool(current["is_sweep_blocked"])
            and count_sweeps(current, status="failed") > failed_before_rescan,
        )  # fmt: skip
        CHECKS.require(
            await context.chain.read_usdc_balance(deposit_address) == underpaid_base_units,
            message=f"{invoice_id}: the skipped USDC left the deposit",
        )
        CHECKS.require(
            not rescanned_invoice["has_late_payment"],
            message=f"{invoice_id}: the credited USDC the skipped sweeps left was flagged as a late payment",
        )
    finally:
        await call_usdc_blacklister(context, "unBlacklist(address)", destination)
    exit_code, sweep_output = await context.compose.run_operator_cli("sweep-invoice", invoice_id)
    CHECKS.require(exit_code == 0, message=f"sweep-invoice exited {exit_code}: {sweep_output[-500:]}")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="the USDC swept by hand, still not late",
        condition=lambda current: not current["is_sweep_blocked"]
        and count_sweeps(current, status="final", asset_symbol="USDC") == 1,
    )  # fmt: skip
    CHECKS.require(not invoice["has_late_payment"], message=f"{invoice_id}: flagged late once the USDC was swept")
    return {"invoice_id": invoice_id, "status": invoice["status"], "sweeps": invoice["sweeps"]}


# The watcher's test-only hook (backend settlements/configuration.py): resolutions named `kind:status` raise after the
# operation's new status is written and before its invoice effect, so the transaction rolls back whole.
RESOLVE_FAILURE_HOOK_SETTING = "PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE"


async def restart_watcher_with_resolve_failures(context: ForkStack, failing_resolutions: str) -> None:
    """Rewrite the hook's line of the stack's env file (empty: no line) and recreate the watcher on it: a restart."""
    kept_lines = [
        line
        for line in context.environment.path.read_text().splitlines()
        if not line.startswith(f"{RESOLVE_FAILURE_HOOK_SETTING}=")
    ]
    if failing_resolutions:
        kept_lines.append(f"{RESOLVE_FAILURE_HOOK_SETTING}={failing_resolutions}")
    context.environment.path.write_text("".join(f"{line}\n" for line in kept_lines))
    await context.compose.run("up", "-d", "--no-deps", "--force-recreate", "watcher")


async def wait_for_injected_resolve_failure(context: ForkStack, operation_id: str, *, timeout_seconds: float) -> int:
    """Wait until the watcher logged the hook's failure for that operation; how many times it has so far."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        failures = [
            record
            for record in await read_watcher_log_records(context, operation="settlement_step")
            if str(record.get("operation_id")) == operation_id and RESOLVE_FAILURE_HOOK_SETTING in json.dumps(record)
        ]
        if failures:
            return len(failures)
        CHECKS.require(
            time.monotonic() < deadline, message=f"operation {operation_id}: no injected resolve failure logged"
        )
        await asyncio.sleep(3)


async def read_operation_status(context: ForkStack, operation_id: str) -> str:
    return await context.database.run_sql(f"SELECT status FROM outgoing_operations WHERE id = {int(operation_id)}")  # noqa: S608


async def wait_for_operation_id(context: ForkStack, invoice_id: str, *, kind: str) -> str:
    deadline = time.monotonic() + 120
    while not (
        operation_id := await context.database.run_sql(
            f"SELECT id FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = '{kind}' ORDER BY id LIMIT 1",  # noqa: S608
        )
    ):
        CHECKS.require(time.monotonic() < deadline, message=f"{invoice_id}: no {kind} recorded")
        await asyncio.sleep(1)
    return operation_id


async def count_account_events(context: ForkStack, invoice_id: str, *, event_type: str) -> int:
    return (await context.database.read_account_event_types(invoice_id)).count(event_type)


async def scenario_refund_final_applied_once_after_a_failed_resolve(context: ForkStack) -> dict[str, object]:
    """A refund's ``final`` and its ``invoice.refunded`` commit together (2026-10-12): with the watcher failing every
    time between the two, the refund stays ``mined`` and no event is recorded; restarted without the failure, the
    refund goes final and ``invoice.refunded`` is recorded exactly once."""
    payer = HARNESS_ACCOUNTS[20].address
    await restart_watcher_with_resolve_failures(context, "refund:final")
    try:
        invoice = await context.api.create_invoice(
            amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL],
            destination_address=context.operator_destination_address, note="e2e refund final after a failed resolve",
        )  # fmt: skip
        invoice_id = str(invoice["id"])
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer, to=str(invoice["deposit_address"]),
                             value_wei=40 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        payer_balance_before = await context.chain.read_native_balance(payer)  # the refund waits for finality
        operation_id = await wait_for_operation_id(context, invoice_id, kind="refund")
        failures = await wait_for_injected_resolve_failure(context, operation_id, timeout_seconds=180)
        await asyncio.sleep(4)  # a few more failing passes
        status_while_failing = await read_operation_status(context, operation_id)
        CHECKS.require(
            status_while_failing == "mined",
            message=f"refund {operation_id} is {status_while_failing} while its resolve fails",
        )
        CHECKS.require(
            await count_account_events(context, invoice_id, event_type="invoice.refunded") == 0,
            message="invoice.refunded recorded while the refund's resolve rolled back",
        )
        # Ten failed passes in a row alert the operator at the next alert check (once a minute).
        step_failing_alert_seconds = await wait_for_operator_alert_by_problem_key(
            context, f"operation_step_failing:{operation_id}", timeout_seconds=150
        )
    finally:
        await restart_watcher_with_resolve_failures(context, "")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final refund", condition=context.api.is_last_refund_final
    )
    await context.database.wait_for_account_events(invoice_id, expected_types={"invoice.refunded"})
    await asyncio.sleep(5)  # a few more ticks: nothing applied twice
    refunded_events = await count_account_events(context, invoice_id, event_type="invoice.refunded")
    CHECKS.require(refunded_events == 1, message=f"invoice.refunded recorded {refunded_events} times")
    CHECKS.require(await count_refund_operations(context, invoice_id) == 1, message="not exactly one refund")
    refunded_wei = await context.chain.read_native_balance(payer) - payer_balance_before
    CHECKS.require(
        refunded_wei == 38 * NATIVE_UNIT_WEI, message=f"payer got {refunded_wei} wei back, expected 38 {NATIVE_SYMBOL}"
    )
    return {"invoice_id": invoice_id, "operation_id": operation_id, "failed_resolves_logged": failures,
            "status_while_failing": status_while_failing, "step_failing_alert_seconds": step_failing_alert_seconds,
            "refunds": invoice["refunds"],
            "account_events": await context.database.read_account_event_types(invoice_id)}  # fmt: skip


async def scenario_refund_needs_owner_applied_once_after_a_failed_resolve(context: ForkStack) -> dict[str, object]:
    """A refund's ``needs_owner`` and its ``refund.needs_owner`` commit together (2026-10-12): with the watcher failing
    between the two, the abandoned refund stays ``broadcast`` with no event; restarted without the failure, it waits
    for the owner and ``refund.needs_owner`` is recorded exactly once."""
    payer = HARNESS_ACCOUNTS[21]
    await restart_watcher_with_resolve_failures(context, "refund:needs_owner")
    try:
        invoice_id, operation_id, _, taking_hash = await abandon_automatic_refund_attempt(
            context, payer=payer, note="e2e needs_owner after a failed resolve"
        )
        # The watcher decides NONCE_TAKEN_ELSEWHERE_AFTER (5 min) after its newest attempt.
        failures = await wait_for_injected_resolve_failure(context, operation_id, timeout_seconds=420)
        await asyncio.sleep(4)
        status_while_failing = await read_operation_status(context, operation_id)
        CHECKS.require(
            status_while_failing == "broadcast",
            message=f"refund {operation_id} is {status_while_failing} while its resolve fails",
        )
        CHECKS.require(
            await count_account_events(context, invoice_id, event_type="refund.needs_owner") == 0,
            message="refund.needs_owner recorded while the refund's resolve rolled back",
        )
    finally:
        await restart_watcher_with_resolve_failures(context, "")
    await context.api.wait_for_invoice(
        invoice_id, description="needs_owner",
        condition=lambda current: current["refunds"][-1]["status"] == "needs_owner",
    )  # fmt: skip
    await context.database.wait_for_account_events(invoice_id, expected_types={"refund.needs_owner"})
    await asyncio.sleep(5)
    needs_owner_events = await count_account_events(context, invoice_id, event_type="refund.needs_owner")
    CHECKS.require(needs_owner_events == 1, message=f"refund.needs_owner recorded {needs_owner_events} times")
    # Free the reserved amount, so the float is whole for what follows.
    exit_code, output = await context.compose.run_operator_cli(
        "refunds", "mark-unpaid", operation_id, "--nonce-taken-by", taking_hash
    )
    CHECKS.require(exit_code == 0 and "is now failed" in output, message=f"mark-unpaid: {output[-400:]}")
    return {"invoice_id": invoice_id, "operation_id": operation_id, "failed_resolves_logged": failures,
            "status_while_failing": status_while_failing,
            "account_events": await context.database.read_account_event_types(invoice_id)}  # fmt: skip


async def scenario_sweep_failure_applied_once_after_a_failed_resolve(context: ForkStack) -> dict[str, object]:
    """A sweep's ``failed`` and its ``sweep_blocked`` plus ``invoice.sweep_failed`` commit together (2026-10-12): the
    destination reverts on receipt, so the sweep's estimate reverts; with the watcher failing between the two, the
    sweep stays ``pending`` with no event and no second sweep; restarted without the failure, it fails once, the
    invoice is blocked and ``invoice.sweep_failed`` is recorded exactly once."""
    payer = HARNESS_ACCOUNTS[22].address
    reverting_destination = Account.create().address
    await context.chain.call("anvil_setCode", reverting_destination, ALWAYS_REVERTING_CODE)
    await restart_watcher_with_resolve_failures(context, "sweep:failed")
    try:
        invoice = await context.api.create_invoice(
            amount="2", currency=NATIVE_SYMBOL, asset_symbols=[NATIVE_SYMBOL], destination_address=reverting_destination,
            allow_contract_destination=True, note="e2e sweep failure after a failed resolve",
        )  # fmt: skip
        invoice_id = str(invoice["id"])
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer, to=str(invoice["deposit_address"]),
                             value_wei=2 * NATIVE_UNIT_WEI),
        )  # fmt: skip
        operation_id = await wait_for_operation_id(context, invoice_id, kind="sweep")
        failures = await wait_for_injected_resolve_failure(context, operation_id, timeout_seconds=180)
        await asyncio.sleep(4)
        status_while_failing = await read_operation_status(context, operation_id)
        CHECKS.require(
            status_while_failing == "pending",
            message=f"sweep {operation_id} is {status_while_failing} while its resolve fails",
        )
        CHECKS.require(
            not await read_invoice_flag(context, invoice_id, condition="sweep_blocked"),
            message="sweep_blocked set on a rollback",
        )
        CHECKS.require(
            await count_account_events(context, invoice_id, event_type="invoice.sweep_failed") == 0,
            message="invoice.sweep_failed recorded while the sweep's resolve rolled back",
        )
    finally:
        await restart_watcher_with_resolve_failures(context, "")
    deadline = time.monotonic() + 120
    while await read_operation_status(context, operation_id) != "failed":
        CHECKS.require(time.monotonic() < deadline, message=f"sweep {operation_id} did not fail after the restart")
        await asyncio.sleep(1)
    await context.database.wait_for_account_events(invoice_id, expected_types={"invoice.sweep_failed"})
    await asyncio.sleep(5)  # a few more ticks: blocked, so no second sweep and no second event
    CHECKS.require(
        await read_invoice_flag(context, invoice_id, condition="sweep_blocked"),
        message="the failed sweep left sweep_blocked unset",
    )
    sweep_failed_events = await count_account_events(context, invoice_id, event_type="invoice.sweep_failed")
    CHECKS.require(sweep_failed_events == 1, message=f"invoice.sweep_failed recorded {sweep_failed_events} times")
    statement = f"SELECT count(*) FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = 'sweep'"  # noqa: S608
    sweep_count = int(await context.database.run_sql(statement))
    CHECKS.require(sweep_count == 1, message=f"{sweep_count} sweeps recorded for a blocked invoice")
    return {"invoice_id": invoice_id, "operation_id": operation_id, "failed_resolves_logged": failures,
            "status_while_failing": status_while_failing,
            "account_events": await context.database.read_account_event_types(invoice_id)}  # fmt: skip


async def delete_invoice_rows(context: ForkStack, invoice_id: str) -> None:
    """The invoice and every row naming it, as if Postgres had lost them: no row keeps its salt."""
    CHECKS.require(
        re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id) is not None, message=f"not an invoice id: {invoice_id!r}"
    )
    await context.database.run_sql(
        "DO $$ DECLARE table_name_with_invoice text; BEGIN "
        "FOR table_name_with_invoice IN SELECT table_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND column_name = 'invoice_id' LOOP "
        f"EXECUTE format('DELETE FROM %I WHERE invoice_id = %L', table_name_with_invoice, '{invoice_id}'); END LOOP; "
        f"DELETE FROM invoices WHERE id = '{invoice_id}'; END $$",
    )


def read_recovered_field(output: str, field: str) -> str:
    """A ``\t<field>\t<value>`` line of ``recover-deposit``; for ``balance``, ``field`` is ``balance\t<symbol>``."""
    for line in output.splitlines():
        if line.startswith(f"\t{field}\t"):
            return line.removeprefix(f"\t{field}\t")
    raise AssertionError(f"recover-deposit printed no {field!r} line: {output[-800:]}")


async def scenario_deposit_recovered_after_its_invoice_row_is_lost(context: ForkStack) -> dict[str, object]:
    destination = Account.create().address
    payer = HARNESS_ACCOUNTS[23].address
    third_party = HARNESS_ACCOUNTS[24].address
    native_payment_wei = NATIVE_UNIT_WEI
    # Stopped first, so nothing sweeps or records the deposit before its row is lost.
    await run_watcher_compose_command(context, "stop")
    try:
        invoice = await context.api.create_invoice(
            amount="5", currency="USD", asset_symbols=["USDC"], destination_address=destination,
            note="e2e deposit recovered without its row",
        )  # fmt: skip
        invoice_id = str(invoice["id"])
        deposit_address = str(invoice["deposit_address"])
        amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        stored_salt_hex = await context.database.run_sql(
            f"SELECT encode(invoice_salt, 'hex') FROM invoices WHERE id = '{invoice_id}'"
        )
        invoice_salt_seed = context.environment.read_setting("PAY_INVOICE_SALT_SEED")
        derived_salt_hex = hmac.digest(bytes.fromhex(invoice_salt_seed), invoice_id.encode("ascii"), "sha256").hex()
        CHECKS.require(
            stored_salt_hex == derived_salt_hex, message="the stored salt is not HMAC-SHA256(seed, invoice id)"
        )
        await context.chain.fund_with_usdc(payer, base_units=amount_base_units)
        transfer_data = context.chain.build_erc20_transfer_data(deposit_address, base_units=amount_base_units)
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer, to=USDC_ADDRESS, data=transfer_data),
        )
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=payer, to=deposit_address, value_wei=native_payment_wei),
        )
        await delete_invoice_rows(context, invoice_id)
        remaining_rows = await context.database.run_sql(
            f"SELECT count(*) FROM invoices WHERE id = '{invoice_id}' OR deposit_address = '{deposit_address}'",  # noqa: S608
        )
        CHECKS.require(remaining_rows == "0", message=f"{remaining_rows} invoice rows left after the wipe")
        api_log = await context.compose.run("logs", "--no-color", "--no-log-prefix", "api")
        CHECKS.require(
            invoice_salt_seed not in api_log and derived_salt_hex not in api_log,
            message="the API log holds a seed or salt",
        )
        captured_lines = [line for line in api_log.splitlines() if invoice_id in line and "invoice_create" in line]
        CHECKS.require(len(captured_lines) == 1, message=f"{len(captured_lines)} invoice_create lines for {invoice_id}")
        captured_record = json.loads(captured_lines[0])
        CHECKS.require(
            captured_record.get("deposit_address") == deposit_address
            and captured_record.get("destination_address") == destination,
            message=f"the invoice_create line names {captured_record}",
        )
        (context.scratch_folder / "recovery_invoice_create.jsonl").write_text(captured_lines[0] + "\n")
        # An unreachable database: recovery must not need one.
        exit_code, output = await context.compose.run_operator_cli(
            "recover-deposit", "--from-log", "-", input_text=captured_lines[0] + "\n",
            run_options=["-e", "DATABASE_URL=postgresql+psycopg://nobody:nothing@database-is-gone:5432/pay"],
        )  # fmt: skip
        CHECKS.require(exit_code == 0, message=f"recover-deposit exited {exit_code}: {output[-800:]}")
        CHECKS.require(
            f"deposit {deposit_address}" in output,
            message=f"recover-deposit predicted another address: {output[-800:]}",
        )
        recovered_usdc = Decimal(read_recovered_field(output, "balance\tUSDC"))
        recovered_pol = Decimal(read_recovered_field(output, "balance\tPOL"))
        CHECKS.require(
            recovered_usdc == Decimal(amount_base_units).scaleb(-6) and recovered_pol == Decimal(1),
            message=f"recover-deposit shows {recovered_usdc} USDC and {recovered_pol} {NATIVE_SYMBOL}",
        )
        sweep_target = read_recovered_field(output, "sweep to")
        sweep_data = read_recovered_field(output, "sweep data")
        CHECKS.require(
            sweep_target == context.factory_addresses[FORK_CHAIN_KEY],
            message=f"sweep goes to {sweep_target}, not the factory",
        )
        await context.chain.wait_for_receipt(
            await context.chain.send_transaction(sender=third_party, to=sweep_target, data=sweep_data, gas=600_000),
        )
        destination_usdc = await context.chain.read_usdc_balance(destination)
        destination_wei = await context.chain.read_native_balance(destination)
        CHECKS.require(
            destination_usdc == amount_base_units, message=f"destination holds {destination_usdc} USDC base units"
        )
        CHECKS.require(destination_wei == native_payment_wei, message=f"destination holds {destination_wei} wei")
        CHECKS.require(
            await context.chain.read_usdc_balance(deposit_address) == 0
            and await context.chain.read_native_balance(deposit_address) == 0,
            message="money left in the deposit after the sweep",
        )
        # By hand, after the sweep: the same address, nothing left.
        exit_code, typed_output = await context.compose.run_operator_cli(
            "recover-deposit",
            "--invoice-id",
            invoice_id,
            "--destination",
            destination,
            "--chain",
            FORK_CHAIN_KEY,
        )
        CHECKS.require(
            exit_code == 0 and f"deposit {deposit_address}" in typed_output and "nothing to sweep" in typed_output,
            message=f"recover-deposit by hand after the sweep: {exit_code} {typed_output[-800:]}",
        )
    finally:
        await run_watcher_compose_command(context, "start")
    return {"invoice_id": invoice_id, "deposit_address": deposit_address, "recovered_usdc": str(recovered_usdc),
            "recovered_pol": str(recovered_pol), "destination_usdc_base_units": destination_usdc,
            "destination_wei": destination_wei}  # fmt: skip


DISCORD_ACTIVE_WEBHOOK_ID = "123456789012345678"
DISCORD_DELETED_WEBHOOK_ID = "876543210987654321"
# A forum channel's post: the active webhook's URL names it, and every message must carry it.
DISCORD_ACTIVE_THREAD_ID = "998877665544332211"
DISCORD_OPERATOR_WEBHOOK_ID = "112233445566778899"
# The API's public-write budget, 10 a minute per IP (GCRA), is full again a minute after the last write: the operator's
# passkey steps (enroll a passkey and set the Discord webhook, four writes; add a passkey and delete one, five, with
# three refused replays between) each start on a full budget.
PUBLIC_WRITE_BUDGET_REFILL_SECONDS = 60


async def start_webhook_receiver(context: ForkStack) -> None:
    """The receiver answering 500 to the first ``invoice.paid`` of each webhook-id; as Discord, 429 once to the first
    "Paid" message and 404 to ``DISCORD_DELETED_WEBHOOK_ID``."""
    await context.webhook_receiver.start(receiver_environment={
        "WEBHOOK_RECEIVER_FAIL_ONCE_TYPES": "invoice.paid",
        "DISCORD_RECEIVER_DELETED_WEBHOOK_IDS": DISCORD_DELETED_WEBHOOK_ID,
        "DISCORD_RECEIVER_RATE_LIMIT_ONCE_TEXT": "**Paid**",
    })  # fmt: skip


async def check_api_token_invoice_routes(
    context: ForkStack, *, bearer_headers: dict[str, str], invoice_fields: dict[str, object]
) -> dict[str, object]:
    """Bearer create, a repeat with the same order_id, ``?order_id=``, a cookie-only route, an unknown token, and
    creates with only a ``price`` (USD, then a POL amount)."""
    first_reply = await context.http_client.post(f"{API_URL}/invoices", json=invoice_fields, headers=bearer_headers)
    CHECKS.require(
        first_reply.status_code == 201, message=f"bearer create: {first_reply.status_code} {first_reply.text}"
    )
    invoice = first_reply.json()
    invoice_id = str(invoice["id"])
    repeat_reply = await context.http_client.post(f"{API_URL}/invoices", json=invoice_fields, headers=bearer_headers)
    CHECKS.require(repeat_reply.status_code == 201 and repeat_reply.json()["id"] == invoice_id,
          message=f"repeated order_id: {repeat_reply.status_code} {repeat_reply.text[:200]}, expected the same invoice")  # fmt: skip
    found_reply = await context.http_client.get(
        f"{API_URL}/invoices", params={"order_id": invoice_fields["order_id"]}, headers=bearer_headers
    )
    found_invoice_ids = [item["id"] for item in found_reply.json()["items"]]
    CHECKS.require(found_invoice_ids == [invoice_id], message=f"?order_id= found {found_invoice_ids}")
    cookie_only_reply = await context.http_client.get(f"{API_URL}/account/api-tokens", headers=bearer_headers)
    CHECKS.require(
        cookie_only_reply.status_code == 401, message=f"bearer on a cookie-only route: {cookie_only_reply.status_code}"
    )
    unknown_token_reply = await context.http_client.get(
        f"{API_URL}/invoices/{invoice_id}", headers={"Authorization": f"Bearer pay_tok_{'A' * 43}"}
    )
    CHECKS.require(unknown_token_reply.status_code == 401
          and unknown_token_reply.headers.get("www-authenticate", "").startswith("Bearer"),
          message=f"unknown token: {unknown_token_reply.status_code}")  # fmt: skip
    minimal_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={"price": {"amount": "5.00", "currency": "USD"}}, headers=bearer_headers
    )
    CHECKS.require(minimal_reply.status_code == 201,
          message=f"price only: {minimal_reply.status_code} {minimal_reply.text}")  # fmt: skip
    minimal_options = [(option["chain"]["id"], option["asset"]["symbol"])
                       for option in minimal_reply.json()["payment_options"]]  # fmt: skip
    CHECKS.require(bool(minimal_options) and all(chain_key == FORK_CHAIN_KEY for chain_key, _ in minimal_options),
          message=f"price only offered {minimal_options}, expected the account's coins on {FORK_CHAIN_KEY}")  # fmt: skip
    coin_amount_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={"price": {"amount": "1", "currency": "POL"}}, headers=bearer_headers
    )
    CHECKS.require(coin_amount_reply.status_code == 201,
          message=f"POL amount only: {coin_amount_reply.status_code} {coin_amount_reply.text}")  # fmt: skip
    coin_amount_invoice = coin_amount_reply.json()
    CHECKS.require(coin_amount_invoice["price"] == {"amount": "1", "currency": "POL"},
          message=f"POL amount only: price {coin_amount_invoice['price']}")  # fmt: skip
    coin_amount_pair = (coin_amount_invoice["chain"]["id"], (coin_amount_invoice["asset"] or {}).get("symbol"))
    CHECKS.require(coin_amount_pair == (FORK_CHAIN_KEY, "POL") and coin_amount_invoice["status"] == "awaiting_payment",
          message=f"POL amount only: {coin_amount_pair} {coin_amount_invoice['status']}, expected POL picked on {FORK_CHAIN_KEY}")  # fmt: skip
    return invoice


async def wait_for_bearer_invoice_paid(
    context: ForkStack, *, invoice_id: str, bearer_headers: dict[str, str]
) -> dict[str, object]:
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while True:
        invoice_reply = await context.http_client.get(f"{API_URL}/invoices/{invoice_id}", headers=bearer_headers)
        CHECKS.require(invoice_reply.status_code == 200, message=f"bearer read: {invoice_reply.status_code}")
        invoice = invoice_reply.json()
        if invoice["status"] == "paid":
            return invoice
        CHECKS.require(time.monotonic() < deadline, message=f"{invoice_id}: not paid in {SCENARIO_TIMEOUT_SECONDS} s")
        await asyncio.sleep(1)


async def check_signed_webhook_deliveries(
    context: ForkStack, *, webhook_secret: str, invoice_fields: dict[str, object], invoice_id: str
) -> dict[str, object]:
    """``invoice.paid`` answered 500 then delivered again under the same webhook-id; every delivery verifies."""
    records = await context.webhook_receiver.wait_for_records(
        description="invoice.paid delivered after a 500",
        condition=lambda records: [record["answered_status"]
                                   for record in context.webhook_receiver.select_records(records, event_type="invoice.paid")] == [500, 204],
    )  # fmt: skip
    paid_records = context.webhook_receiver.select_records(records, event_type="invoice.paid")
    test_records = context.webhook_receiver.select_records(records, event_type="webhook.test")
    CHECKS.require(len(test_records) == 1, message=f"{len(test_records)} webhook.test deliveries, expected 1")
    paid_webhook_ids = {str(record["headers"]["webhook-id"]) for record in paid_records}  # type: ignore[index]
    CHECKS.require(len(paid_webhook_ids) == 1, message=f"invoice.paid retried under webhook-ids {paid_webhook_ids}")
    webhook_verifier = Webhook(webhook_secret)
    for record in records:
        webhook_verifier.verify(str(record["body"]), dict(record["headers"]))  # type: ignore[call-overload]
    CHECKS.require(
        all(record["path"] == "/hooks/pay?source=e2e" for record in records), message="a delivery lost the URL's path"
    )
    paid_event_data = json.loads(str(paid_records[-1]["body"]))["data"]
    CHECKS.require(set(paid_event_data) == {"invoice"}, message=f"invoice.paid data holds {sorted(paid_event_data)}")
    paid_data = paid_event_data["invoice"]
    CHECKS.require(paid_data["id"] == invoice_id and paid_data["order_id"] == invoice_fields["order_id"]
          and paid_data["metadata"] == invoice_fields["metadata"] and paid_data["status"] == "paid",
          message=f"invoice.paid data: {paid_data.get('id')} {paid_data.get('order_id')} {paid_data.get('status')}")  # fmt: skip
    return {"invoice_paid_webhook_id": paid_webhook_ids.pop(),
            "invoice_paid_answered_statuses": [record["answered_status"] for record in paid_records],
            "received": [(context.webhook_receiver.read_record_type(record), record["answered_status"]) for record in records]}  # fmt: skip


PUBLIC_EVENT_ID_PATTERN = re.compile(r"evt_[1-9A-HJ-NP-Za-km-z]{22}")


async def read_stream_until_caught_up(context: ForkStack, *, last_event_id: str) -> dict[str, object]:
    """Opens the operator account's event stream with that ``Last-Event-ID`` and reads to ``caught_up``: the SSE ids
    sent before it and its ``latest_event_id``."""
    sent_ids: list[str] = []
    stream_headers = {**context.api.account_headers, "Last-Event-ID": last_event_id}
    async with context.http_client.stream(
        "GET", f"{API_URL}/events/stream", headers=stream_headers, timeout=30
    ) as reply:
        CHECKS.require(
            reply.status_code == 200, message=f"stream with Last-Event-ID {last_event_id!r}: {reply.status_code}"
        )
        event_name = ""
        async for line in reply.aiter_lines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("id:"):
                sent_ids.append(line.removeprefix("id:").strip())
            elif line.startswith("data:") and event_name == "caught_up":
                return {"sent_ids": sent_ids, **json.loads(line.removeprefix("data:"))}
    raise AssertionError("the event stream ended before caught_up")


async def check_public_event_ids(
    context: ForkStack, *, bearer_headers: dict[str, str], invoice_paid_webhook_id: str
) -> None:
    """Events go out under random ``evt_`` ids: the token's ``GET /events`` names ``invoice.paid`` by the webhook-id it
    was sent with and pages by the last event's id (an unknown one is 400); the stream catches up at once on a
    ``Last-Event-ID`` that is not an ``evt_`` id, starts over on an unknown one and resumes after one it sent."""
    events_reply = await context.http_client.get(f"{API_URL}/events", headers=bearer_headers)
    CHECKS.require(events_reply.status_code == 200, message=f"GET /events by token: {events_reply.status_code}")
    event_ids = [str(event["id"]) for event in events_reply.json()["items"]]
    CHECKS.require(
        all(PUBLIC_EVENT_ID_PATTERN.fullmatch(event_id) for event_id in event_ids), message=f"event ids {event_ids[:5]}"
    )
    CHECKS.require(
        invoice_paid_webhook_id in event_ids, message=f"webhook-id {invoice_paid_webhook_id} is not an event id"
    )
    first_page_reply = await context.http_client.get(f"{API_URL}/events", params={"limit": 1}, headers=bearer_headers)
    next_cursor = str(first_page_reply.json()["next_cursor"])
    first_page_event_id = first_page_reply.json()["items"][0]["id"]
    CHECKS.require(next_cursor == first_page_event_id and PUBLIC_EVENT_ID_PATTERN.fullmatch(next_cursor) is not None,
          message=f"next_cursor {next_cursor}, page event {first_page_event_id}")  # fmt: skip
    older_page_reply = await context.http_client.get(f"{API_URL}/events", params={"limit": 1, "cursor": next_cursor},
                                               headers=bearer_headers)  # fmt: skip
    older_event_ids = [event["id"] for event in older_page_reply.json().get("items", [])]
    CHECKS.require(older_page_reply.status_code == 200 and len(older_event_ids) == 1 and older_event_ids[0] != next_cursor
          and older_event_ids[0] in event_ids, message=f"page after {next_cursor}: {older_page_reply.text[:200]}")  # fmt: skip
    unknown_cursor_reply = await context.http_client.get(f"{API_URL}/events", params={"cursor": "evt_" + "1" * 22},
                                                   headers=bearer_headers)  # fmt: skip
    CHECKS.require(
        unknown_cursor_reply.status_code == 400, message=f"unknown event cursor: {unknown_cursor_reply.status_code}"
    )
    # Not an evt_ id (a tab from before random ids): caught up at once, with no backlog.
    for malformed_last_event_id in ("1", "evt_not-an-id"):
        caught_up = await read_stream_until_caught_up(context, last_event_id=malformed_last_event_id)
        CHECKS.require(caught_up["sent_ids"] == [] and caught_up["latest_event_id"] is None,
              message=f"Last-Event-ID {malformed_last_event_id!r}: {caught_up}")  # fmt: skip
    # Well formed but not one of the account's events: a first connect.
    caught_up = await read_stream_until_caught_up(context, last_event_id="evt_" + "1" * 22)
    sent_ids = [str(sent_id) for sent_id in caught_up["sent_ids"]]  # type: ignore[union-attr]
    CHECKS.require(
        all(PUBLIC_EVENT_ID_PATTERN.fullmatch(sent_id) for sent_id in sent_ids),
        message=f"unknown id sent {sent_ids[:3]}",
    )
    if caught_up["latest_event_id"] is not None:
        resumed = await read_stream_until_caught_up(context, last_event_id=str(caught_up["latest_event_id"]))
        CHECKS.require(PUBLIC_EVENT_ID_PATTERN.fullmatch(str(resumed["latest_event_id"])) is not None,
              message=f"resumed after {caught_up['latest_event_id']}: {resumed}")  # fmt: skip


async def scenario_api_token_invoice_paid_with_signed_webhook(context: ForkStack) -> dict[str, object]:
    """A fresh account makes an API token and sets a webhook on /settings; its server's bearer token creates an
    invoice with an order_id (a repeat returns the same one), the payment's ``invoice.paid`` arrives signed, again
    under the same webhook-id after a 500, and a revoked token gets 401."""
    payout_address = Account.create().address
    await start_webhook_receiver(context)
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await (await browser.new_context()).new_page()
                await context.passkey_session.add_virtual_authenticator(page)
                await context.passkey_session.sign_up_on_page(page, username=f"e2e_{secrets.token_hex(4)}", payout_address=payout_address)  # fmt: skip
                await page.goto(f"{PUBLIC_BASE_URL}/settings")
                api_token = await AccountSettingsPage(page).make_api_token()
                await AccountSettingsPage(page).close_sheet()
                webhook_secret = await AccountSettingsPage(page).set_webhook(context.webhook_receiver.url)
                await page.click("#settings_send_test_webhook_button")
                await expect(page.get_by_test_id("settings_webhook_delivery_row").first).to_be_visible()
                bearer_headers = {"Authorization": f"Bearer {api_token}"}
                invoice_fields: dict[str, object] = {
                    "price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]},
                    "note": "e2e api token", "order_id": f"shop-order-{secrets.token_hex(4)}",
                    "metadata": {"customer_id": 42},
                }  # fmt: skip
                invoice = await check_api_token_invoice_routes(
                    context, bearer_headers=bearer_headers, invoice_fields=invoice_fields
                )
                invoice_id = str(invoice["id"])
                CHECKS.require(
                    invoice["destination_address"] == payout_address,
                    message="token invoice does not pay the payout address",
                )
                payer = API_TOKEN_SCENARIO_PAYER.address
                await context.chain.fund_with_usdc(payer, base_units=10 * USDC_BASE_UNITS)
                amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
                await context.chain.wait_for_receipt(await context.chain.send_transaction(
                    sender=payer, to=USDC_ADDRESS,
                    data=context.chain.build_erc20_transfer_data(str(invoice["deposit_address"]), base_units=amount_base_units)))  # fmt: skip
                await wait_for_bearer_invoice_paid(context, invoice_id=invoice_id, bearer_headers=bearer_headers)
                delivery_summary = await check_signed_webhook_deliveries(
                    context, webhook_secret=webhook_secret, invoice_fields=invoice_fields, invoice_id=invoice_id
                )
                await check_public_event_ids(context, bearer_headers=bearer_headers,
                                       invoice_paid_webhook_id=str(delivery_summary["invoice_paid_webhook_id"]))  # fmt: skip
                await AccountSettingsPage(page).close_sheet()
                await page.click("#settings_api_tokens_row")
                await page.get_by_test_id("settings_revoke_api_token_button").click()
                await page.click("#settings_confirm_revoke_api_token_button")
                await expect(page.get_by_test_id("settings_api_token_row")).to_have_count(0)
                revoked_reply = await context.http_client.get(
                    f"{API_URL}/invoices/{invoice_id}", headers=bearer_headers
                )
                CHECKS.require(
                    revoked_reply.status_code == 401,
                    message=f"revoked token: {revoked_reply.status_code}, expected 401",
                )
                return {"invoice_id": invoice_id, "order_id": invoice_fields["order_id"], **delivery_summary}
            finally:
                await browser.close()
    finally:
        await context.webhook_receiver.stop()


def read_discord_records(records: list[dict[str, object]], *, discord_webhook_id: str) -> list[dict[str, object]]:
    return [record for record in records
            if record.get("discord") and f"/webhooks/{discord_webhook_id}/" in str(record["path"])]  # fmt: skip


def read_discord_content(record: dict[str, object]) -> str:
    return str(json.loads(str(record["body"]))["content"])


async def set_discord_webhook_in_settings(
    page: Page, *, discord_webhook_id: str, discord_thread_id: str | None = None
) -> None:
    """Sets the Discord webhook in the Discord row's sheet, opening it unless it is open; the sheet stays open."""
    thread_query = f"?thread_id={discord_thread_id}" if discord_thread_id else ""
    if await page.locator("#settings_set_discord_webhook_button").count() == 0:
        await page.click("#settings_discord_row")
    await page.click("#settings_set_discord_webhook_button")
    await page.fill("#settings_discord_webhook_url_input",
              f"https://discord.com/api/webhooks/{discord_webhook_id}/e2e-{secrets.token_urlsafe(48)}{thread_query}")  # fmt: skip
    await page.click("#settings_confirm_discord_webhook_button")
    await expect(page.locator("#settings_discord_webhook_state")).to_contain_text(
        f"Webhook {discord_webhook_id}" + (f", thread {discord_thread_id}" if discord_thread_id else ""),
        timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS,
    )


async def enroll_operator_passkey_on_page(context: ForkStack, *, page: Page) -> None:
    """The operator's account lost its only passkey with the browser that signed it up: the operator mints an
    enrollment link from the shell and the page adds a passkey through it, which signs the page in on /settings."""
    session_reply = await context.http_client.get(f"{API_URL}/sessions/current", headers=context.api.account_headers)
    CHECKS.require(session_reply.status_code == 200, message=f"GET /sessions/current: {session_reply.status_code}")
    exit_code, output = await context.compose.run_operator_cli(
        "mint-passkey-enrollment-link", session_reply.json()["username"]
    )
    CHECKS.require(exit_code == 0, message=f"mint-passkey-enrollment-link exited {exit_code}")
    link_match = re.search(r"/enroll-passkey#([A-Za-z0-9_-]{43})", output)
    if link_match is None:
        raise AssertionError("mint-passkey-enrollment-link printed no link")
    await page.goto(f"{PUBLIC_BASE_URL}/enroll-passkey#{link_match.group(1)}")
    await page.click("#enroll_passkey_button")
    await page.wait_for_url(f"{PUBLIC_BASE_URL}/settings", timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)


async def add_and_delete_operator_passkey_in_settings(
    context: ForkStack, *, page: Page, cdp_session: CDPSession, authenticator_id: str
) -> None:
    """Adds a passkey and deletes the one the page signed in with, each after a passkey check of the account. The
    page's one authenticator approves the addition with the enrolled passkey, then hands it over (the new passkey's
    options exclude the account's passkeys, so it would refuse to make another): as a second device would, it holds
    only the new passkey, which then approves deleting the enrolled one. That signs the page out. In between, the
    stack's session (the cookie alone, on another passkey of the account) replays the addition's approval: spent, it
    adds nothing, and it deletes nothing either (a check made for another purpose); with no approval at all the
    registration options are refused outright."""
    approval_credentials: list[object] = []

    async def drop_approving_passkey_before_registration(route: Route) -> None:
        approval_credentials.append(route.request.post_data_json["credential"])
        await cdp_session.send("WebAuthn.clearCredentials", {"authenticatorId": authenticator_id})
        await route.continue_()

    await page.route(
        "**/api/v1/account/passkeys/registration-options", drop_approving_passkey_before_registration, times=1
    )
    await page.click("#settings_passkeys_row")
    passkey_rows = page.get_by_test_id("settings_passkey_row")
    await expect(passkey_rows).to_have_count(2, timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
    await page.click("#settings_add_passkey_button")
    await expect(passkey_rows).to_have_count(3, timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
    await check_passkey_changes_refused_on_session_alone(context, approval_credential=approval_credentials[0])
    enrolled_passkey_row = passkey_rows.filter(has=page.get_by_test_id("settings_current_passkey_badge"))
    await enrolled_passkey_row.get_by_test_id("settings_delete_passkey_button").click()
    await page.get_by_test_id("settings_confirm_delete_passkey_button").click()
    await expect(page.locator("#gate_sign_in_button")).to_be_visible(timeout=PASSKEY_STEP_TIMEOUT_MILLISECONDS)
    passkeys_reply = await context.http_client.get(f"{API_URL}/account/passkeys", headers=context.api.account_headers)
    CHECKS.require(passkeys_reply.status_code == 200, message=f"GET /account/passkeys: {passkeys_reply.status_code}")
    remaining_passkeys = passkeys_reply.json()["items"]
    CHECKS.require(len(remaining_passkeys) == 2, message=f"{len(remaining_passkeys)} passkeys left, expected 2")
    events_reply = await context.http_client.get(f"{API_URL}/events", headers=context.api.account_headers)
    CHECKS.require(events_reply.status_code == 200, message=f"GET /events: {events_reply.status_code}")
    account_event_types = [event["type"] for event in events_reply.json()["items"]]
    for expected_type in ("account.passkey_enrolled_by_link", "account.passkey_added", "account.passkey_deleted"):
        CHECKS.require(
            expected_type in account_event_types, message=f"no {expected_type} event: {account_event_types[:10]}"
        )
    # The session alone no longer deletes a passkey: the old route is gone.
    delete_reply = await context.http_client.delete(
        f"{API_URL}/account/passkeys/{remaining_passkeys[0]['id']}", headers=context.api.account_headers
    )
    CHECKS.require(
        delete_reply.status_code == 405, message=f"DELETE /account/passkeys/{{id}} answered {delete_reply.status_code}"
    )


async def check_passkey_changes_refused_on_session_alone(context: ForkStack, *, approval_credential: object) -> None:
    """The stack's session cookie, with an addition's approval it did not sign and that was already used: no new
    passkey's options (spent), no deletion (made for another purpose), and none without an approval."""
    replayed_reply = await context.http_client.post(f"{API_URL}/account/passkeys/registration-options",
                                              json={"credential": approval_credential}, headers=context.api.account_headers)  # fmt: skip
    CHECKS.require(replayed_reply.status_code == 400 and replayed_reply.json().get("code") == "passkey_challenge_expired",
          message=f"replayed approval for new passkey options: {replayed_reply.status_code} {replayed_reply.text[:200]}")  # fmt: skip
    passkeys_reply = await context.http_client.get(f"{API_URL}/account/passkeys", headers=context.api.account_headers)
    session_passkey_id = next(passkey["id"] for passkey in passkeys_reply.json()["items"]
                              if passkey["is_current_session"])  # fmt: skip
    deletion_reply = await context.http_client.post(f"{API_URL}/account/passkeys/{session_passkey_id}/deletion",
                                              json={"credential": approval_credential}, headers=context.api.account_headers)  # fmt: skip
    CHECKS.require(deletion_reply.status_code == 400,
          message=f"addition approval sent to delete a passkey: {deletion_reply.status_code} {deletion_reply.text[:200]}")  # fmt: skip
    unapproved_reply = await context.http_client.post(f"{API_URL}/account/passkeys/registration-options", json={},
                                                headers=context.api.account_headers)  # fmt: skip
    # A request body that fails validation is 400 `validation_error` here (app/shared/exception_handlers.py), not 422.
    CHECKS.require(unapproved_reply.status_code == 400 and unapproved_reply.json().get("code") == "validation_error",
          message=f"new passkey options with no approval: {unapproved_reply.status_code} {unapproved_reply.text[:200]}")  # fmt: skip


async def check_operator_alert_reaches_discord(context: ForkStack, *, browser: Browser) -> str:
    """The operator's account (the stack's, its passkey gone with the browser that signed it up) gets a passkey
    through an enrollment link and sets a Discord webhook with it, then adds and deletes a passkey on /settings; a host
    alert recorded by the CLI arrives at the webhook. Answers its content."""
    await asyncio.sleep(PUBLIC_WRITE_BUDGET_REFILL_SECONDS)
    operator_browser_context = await browser.new_context()
    try:
        page = await operator_browser_context.new_page()
        cdp_session = await page.context.new_cdp_session(page)
        await cdp_session.send("WebAuthn.enable")
        authenticator_id = str(
            (await cdp_session.send("WebAuthn.addVirtualAuthenticator", {"options": VIRTUAL_AUTHENTICATOR_OPTIONS}))[
                "authenticatorId"
            ]
        )
        await enroll_operator_passkey_on_page(context, page=page)
        await set_discord_webhook_in_settings(page, discord_webhook_id=DISCORD_OPERATOR_WEBHOOK_ID)
        await AccountSettingsPage(page).close_sheet()
        await asyncio.sleep(PUBLIC_WRITE_BUDGET_REFILL_SECONDS)
        await add_and_delete_operator_passkey_in_settings(
            context, page=page, cdp_session=cdp_session, authenticator_id=authenticator_id
        )
    finally:
        await operator_browser_context.close()
    exit_code, output = await context.compose.run_operator_cli("record-operator-alert", "--kind", "backup_failed")
    CHECKS.require(exit_code == 0, message=f"record-operator-alert exited {exit_code}: {output[-500:]}")
    records = await context.webhook_receiver.wait_for_records(description="the operator alert's Discord message", condition=lambda records: any(
        "**Needs the operator**" in read_discord_content(record) and record["answered_status"] == 204
        for record in read_discord_records(records, discord_webhook_id=DISCORD_OPERATOR_WEBHOOK_ID)))  # fmt: skip
    alert_record = next(record for record in read_discord_records(records, discord_webhook_id=DISCORD_OPERATOR_WEBHOOK_ID)
                        if "**Needs the operator**" in read_discord_content(record))  # fmt: skip
    alert_body = json.loads(str(alert_record["body"]))
    alert_content = str(alert_body["content"])
    CHECKS.require(
        alert_body["allowed_mentions"] == {"parse": []},
        message=f"alert allowed_mentions {alert_body['allowed_mentions']}",
    )
    CHECKS.require(alert_content.startswith("**Needs the operator** (host, backup failed): The hourly Postgres backup"),
          message=f"alert content: {alert_content}")  # fmt: skip
    CHECKS.require(alert_body["username"] == "pay-7331", message=f"alert username {alert_body.get('username')}")
    CHECKS.require(alert_content.endswith(f"Reminder every 1 h while it lasts (Settings, Discord) · {PUBLIC_BASE_URL}/activity"),
          message=f"alert content: {alert_content}")  # fmt: skip
    CHECKS.require(
        "`journalctl -u pay-7331-backup`" in alert_content, message=f"alert command not left as code: {alert_content}"
    )
    CHECKS.require(len(alert_content) <= 2000 and "0x" not in alert_content, message=f"alert content: {alert_content}")
    return alert_content


async def scenario_discord_messages_for_invoice_events(context: ForkStack) -> dict[str, object]:
    """A fresh account sets a Discord webhook on /settings and sends a test message; its paid invoice's "Paid" line
    arrives (429 once, then sent after ``retry_after``) with no mentions parsed, into the thread its URL named; a
    webhook Discord answers a bare 404 for is marked deleted and /settings says so. Then an operator alert reaches the operator account's own Discord webhook."""
    payout_address = Account.create().address
    await start_webhook_receiver(context)
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await (await browser.new_context()).new_page()
                await context.passkey_session.add_virtual_authenticator(page)
                session_token = await context.passkey_session.sign_up_on_page(page, username=f"e2e_{secrets.token_hex(4)}",
                                                        payout_address=payout_address)  # fmt: skip
                account_headers = context.passkey_session.build_request_headers(session_token)
                await page.goto(f"{PUBLIC_BASE_URL}/settings")
                await set_discord_webhook_in_settings(page, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID,
                                                discord_thread_id=DISCORD_ACTIVE_THREAD_ID)  # fmt: skip
                await page.click("#settings_send_test_discord_message_button")
                await context.webhook_receiver.wait_for_records(description="the Discord test message", condition=lambda records: any(
                    "Test message" in read_discord_content(record) and record["answered_status"] == 204
                    for record in read_discord_records(records, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID)))  # fmt: skip
                note = "e2e @everyone *discord* <@123>"
                reply = await context.http_client.post(f"{API_URL}/invoices", headers=account_headers, json={
                    "price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]},
                    "note": note})  # fmt: skip
                CHECKS.require(reply.status_code == 201, message=f"create invoice: {reply.status_code} {reply.text}")
                invoice = reply.json()
                invoice_id = str(invoice["id"])
                payer = DISCORD_SCENARIO_PAYER.address
                await context.chain.fund_with_usdc(payer, base_units=10 * USDC_BASE_UNITS)
                await context.chain.wait_for_receipt(await context.chain.send_transaction(
                    sender=payer, to=USDC_ADDRESS,
                    data=context.chain.build_erc20_transfer_data(str(invoice["deposit_address"]),
                                                   base_units=context.chain.to_base_units(str(invoice["amount_due"]), decimals=6))))  # fmt: skip
                records = await context.webhook_receiver.wait_for_records(description="the Paid message after a 429", condition=lambda records: [
                    record["answered_status"] for record in read_discord_records(records, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID)
                    if "**Paid**" in read_discord_content(record)] == [429, 204])  # fmt: skip
                active_records = read_discord_records(records, discord_webhook_id=DISCORD_ACTIVE_WEBHOOK_ID)
                paid_record = next(record for record in active_records
                                   if "**Paid**" in read_discord_content(record) and record["answered_status"] == 204)  # fmt: skip
                paid_body = json.loads(str(paid_record["body"]))
                paid_content = str(paid_body["content"])
                CHECKS.require(
                    paid_body["allowed_mentions"] == {"parse": []},
                    message=f"allowed_mentions {paid_body['allowed_mentions']}",
                )
                CHECKS.require(paid_content.startswith("**Paid**: 5.00 USD (5.00 USDC)") and f"/i/{invoice_id}" in paid_content,
                      message=f"Paid content: {paid_content}")  # fmt: skip
                CHECKS.require(
                    "\\@everyone \\*discord\\* \\<\\@123\\>" in paid_content,
                    message=f"note not escaped: {paid_content}",
                )
                CHECKS.require(
                    all("0x" not in read_discord_content(record) for record in active_records),
                    message="an address in a message",
                )
                CHECKS.require(all(str(record["user_agent"]).startswith("DiscordBot (") for record in active_records),
                      message="a message without a DiscordBot User-Agent")  # fmt: skip
                CHECKS.require(all(f"thread_id={DISCORD_ACTIVE_THREAD_ID}" in str(record["path"]) for record in active_records),
                      message="a message to the active webhook without its thread id")  # fmt: skip
                await set_discord_webhook_in_settings(page, discord_webhook_id=DISCORD_DELETED_WEBHOOK_ID)
                await page.click("#settings_send_test_discord_message_button")
                await context.webhook_receiver.wait_for_records(description="the 404 from the deleted Discord webhook", condition=lambda records: any(
                    record["answered_status"] == 404
                    for record in read_discord_records(records, discord_webhook_id=DISCORD_DELETED_WEBHOOK_ID)))  # fmt: skip
                await page.reload()
                await expect(page.get_by_test_id("settings_discord_row_value")).to_have_text(
                    "Gone in Discord", timeout=SCENARIO_TIMEOUT_SECONDS * 1000
                )
                await page.click("#settings_discord_row")
                await expect(page.locator("#settings_discord_webhook_deleted")).to_be_visible(
                    timeout=SCENARIO_TIMEOUT_SECONDS * 1000
                )
                await expect(page.locator("#settings_send_test_discord_message_button")).to_have_count(0)
                test_reply = await context.http_client.post(
                    f"{API_URL}/account/discord-webhook/test-messages", headers=account_headers
                )
                CHECKS.require(
                    test_reply.status_code == 409,
                    message=f"test message to a deleted webhook: {test_reply.status_code}",
                )
                deleted_records = read_discord_records(await context.webhook_receiver.read_records(),
                                                       discord_webhook_id=DISCORD_DELETED_WEBHOOK_ID)  # fmt: skip
                CHECKS.require(
                    len(deleted_records) == 1,
                    message=f"{len(deleted_records)} requests to the deleted webhook, expected 1",
                )
                operator_alert_content = await check_operator_alert_reaches_discord(context, browser=browser)
                return {"invoice_id": invoice_id, "paid_content": paid_content,
                        "operator_alert_content": operator_alert_content,
                        "received": [(read_discord_content(record)[:40], record["answered_status"])
                                     for record in await context.webhook_receiver.read_records() if record.get("discord")]}  # fmt: skip
            finally:
                await browser.close()
    finally:
        await context.webhook_receiver.stop()


async def create_account_invoice_reply(
    context: ForkStack, *, amount: str, currency: str, asset_symbols: list[str], **fields: object
) -> httpx.Response:
    """``POST /invoices`` by the stack's account session, answered as it comes (``create_invoice`` raises on a refusal)."""
    return await context.http_client.post(
        f"{API_URL}/invoices",
        json={
            "price": {"amount": amount, "currency": currency},
            "accepted_assets": {FORK_CHAIN_KEY: asset_symbols},
            **fields,
        },
        headers=context.api.account_headers,
    )


async def scenario_refreshed_order_paid_and_late_money_on_the_old_deposit(context: ForkStack) -> dict[str, object]:
    """``replace_expired`` (2026-10-21): a live invoice comes back unchanged; once it expired, a new invoice with a new
    deposit replaces it for the order (``?order_id=`` finds the new one, the two point at each other) and is paid;
    POL sent afterwards to the old deposit is late money on the old invoice, swept to the destination, and the new
    invoice's amounts do not move. An order whose expired invoice got late money is refused 409
    ``invoice_not_replaceable``."""
    destination = Account.create().address
    payer = REFRESH_SCENARIO_PAYER.address
    order_id = f"e2e-refresh-{secrets.token_hex(4)}"
    invoice_fields: dict[str, object] = {
        "amount": "1", "currency": NATIVE_SYMBOL, "asset_symbols": [NATIVE_SYMBOL], "destination_address": destination,
        "note": "e2e refresh", "lifetime_seconds": 300, "order_id": order_id,
    }  # fmt: skip
    old_invoice = await context.api.create_invoice(**invoice_fields)
    old_invoice_id = str(old_invoice["id"])
    live_refresh = await context.api.create_invoice(**invoice_fields, replace_expired=True)
    CHECKS.require(live_refresh["id"] == old_invoice_id, message=f"refresh of a live invoice made {live_refresh['id']}")
    await context.database.expire_invoice_now(invoice_id=old_invoice_id)
    new_invoice = await context.api.create_invoice(**invoice_fields, replace_expired=True)
    new_invoice_id = str(new_invoice["id"])
    CHECKS.require(new_invoice_id != old_invoice_id and new_invoice["status"] == "awaiting_payment",
          message=f"refresh answered {new_invoice_id} {new_invoice['status']}")  # fmt: skip
    CHECKS.require(new_invoice["replaces_invoice_id"] == old_invoice_id and new_invoice["order_id"] == order_id,
          message=f"new invoice links {new_invoice['replaces_invoice_id']} {new_invoice['order_id']}")  # fmt: skip
    CHECKS.require(
        new_invoice["deposit_address"] != old_invoice["deposit_address"], message="the refresh kept the old deposit"
    )
    old_invoice = await context.api.read_invoice(old_invoice_id)
    CHECKS.require(old_invoice["replaced_by_invoice_id"] == new_invoice_id and old_invoice["status"] == "expired",
          message=f"old invoice: {old_invoice['replaced_by_invoice_id']} {old_invoice['status']}")  # fmt: skip
    found_reply = await context.http_client.get(
        f"{API_URL}/invoices", params={"order_id": order_id}, headers=context.api.account_headers
    )
    found_invoice_ids = [item["id"] for item in found_reply.json()["items"]]
    CHECKS.require(found_invoice_ids == [new_invoice_id], message=f"?order_id= found {found_invoice_ids}")
    repeated_refresh = await context.api.create_invoice(**invoice_fields, replace_expired=True)
    CHECKS.require(repeated_refresh["id"] == new_invoice_id, message=f"a second refresh made {repeated_refresh['id']}")
    await context.chain.wait_for_receipt(await context.chain.send_transaction(
        sender=payer, to=str(new_invoice["deposit_address"]), value_wei=NATIVE_UNIT_WEI))  # fmt: skip
    new_invoice = await context.api.wait_for_invoice(new_invoice_id, description="the refreshed invoice paid and swept",
                                   condition=lambda current: current["status"] == "paid" and context.api.is_last_sweep_final(current))  # fmt: skip
    await context.chain.wait_for_receipt(await context.chain.send_transaction(
        sender=payer, to=str(old_invoice["deposit_address"]), value_wei=NATIVE_UNIT_WEI))  # fmt: skip
    old_invoice = await context.api.wait_for_invoice(old_invoice_id, description="late money on the old deposit swept",
                                   condition=lambda current: bool(current["has_late_payment"]) and context.api.is_last_sweep_final(current))  # fmt: skip
    CHECKS.require(old_invoice["status"] == "expired" and context.chain.to_base_units(str(old_invoice["amount_received"]), decimals=18) == 0,
          message=f"old invoice after late money: {old_invoice['status']} {old_invoice['amount_received']}")  # fmt: skip
    new_invoice_after = await context.api.read_invoice(new_invoice_id)
    CHECKS.require(new_invoice_after["amount_received"] == new_invoice["amount_received"] == new_invoice["amount_due"]
          and new_invoice_after["status"] == "paid" and not new_invoice_after["has_late_payment"],
          message=f"new invoice after the old one's late money: {new_invoice_after['amount_received']} "
          f"{new_invoice_after['status']} late={new_invoice_after['has_late_payment']}")  # fmt: skip
    destination_balance = await context.chain.read_native_balance(destination)
    CHECKS.require(
        destination_balance == 2 * NATIVE_UNIT_WEI,
        message=f"destination holds {destination_balance} wei, expected 2 POL",
    )
    old_event_types = await context.database.wait_for_account_events(
        old_invoice_id, expected_types={"invoice.expired", "invoice.late_payment", "invoice.swept"}
    )
    paid_order_refresh = await context.api.create_invoice(**invoice_fields, replace_expired=True)
    CHECKS.require(
        paid_order_refresh["id"] == new_invoice_id, message=f"refresh of a paid order made {paid_order_refresh['id']}"
    )
    late_order_fields = {**invoice_fields, "order_id": f"{order_id}-late"}
    late_invoice = await context.api.create_invoice(**late_order_fields)
    late_invoice_id = str(late_invoice["id"])
    await context.database.expire_invoice_now(invoice_id=late_invoice_id)
    await context.chain.wait_for_receipt(await context.chain.send_transaction(
        sender=payer, to=str(late_invoice["deposit_address"]), value_wei=NATIVE_UNIT_WEI))  # fmt: skip
    await context.api.wait_for_invoice(late_invoice_id, description="late money flagged",
                     condition=lambda current: bool(current["has_late_payment"]))  # fmt: skip
    refused_reply = await create_account_invoice_reply(context, **late_order_fields, replace_expired=True)
    CHECKS.require(refused_reply.status_code == 409 and refused_reply.json()["code"] == "invoice_not_replaceable",
          message=f"refresh after late money: {refused_reply.status_code} {refused_reply.text[:200]}")  # fmt: skip
    return {"old_invoice_id": old_invoice_id, "new_invoice_id": new_invoice_id, "destination_wei": destination_balance,
            "old_invoice_events": old_event_types, "refused_refresh": refused_reply.json()["code"]}  # fmt: skip


async def check_token_invoice_actions(context: ForkStack, *, bearer_headers: dict[str, str]) -> dict[str, object]:
    """By the token: cancel an unpaid invoice, and accept a short USDC payment as paid."""
    base_fields: dict[str, object] = {
        "price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]},
    }  # fmt: skip
    cancelled_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={**base_fields, "note": "e2e token cancel"}, headers=bearer_headers
    )
    CHECKS.require(
        cancelled_reply.status_code == 201,
        message=f"token create: {cancelled_reply.status_code} {cancelled_reply.text}",
    )
    cancelled_invoice_id = str(cancelled_reply.json()["id"])
    cancel_reply = await context.http_client.post(
        f"{API_URL}/invoices/{cancelled_invoice_id}/cancel", headers=bearer_headers
    )
    CHECKS.require(cancel_reply.status_code == 200 and cancel_reply.json()["status"] == "cancelled",
          message=f"token cancel: {cancel_reply.status_code} {cancel_reply.text[:200]}")  # fmt: skip
    partial_reply = await context.http_client.post(
        f"{API_URL}/invoices", json={**base_fields, "note": "e2e token partial"}, headers=bearer_headers
    )
    partial_invoice = partial_reply.json()
    partial_invoice_id = str(partial_invoice["id"])
    payer = MERCHANT_ROUTES_SCENARIO_PAYER.address
    await context.chain.fund_with_usdc(payer, base_units=20 * USDC_BASE_UNITS)
    await context.chain.wait_for_receipt(await context.chain.send_transaction(
        sender=payer, to=USDC_ADDRESS,
        data=context.chain.build_erc20_transfer_data(str(partial_invoice["deposit_address"]), base_units=2 * USDC_BASE_UNITS)))  # fmt: skip
    await wait_for_token_invoice(context, invoice_id=partial_invoice_id, bearer_headers=bearer_headers,
                           condition=lambda current: current["status"] == "underpaid")  # fmt: skip
    accept_reply = await context.http_client.post(
        f"{API_URL}/invoices/{partial_invoice_id}/accept-partial-payment", headers=bearer_headers
    )
    accepted_invoice = accept_reply.json()
    CHECKS.require(accept_reply.status_code == 200 and accepted_invoice["status"] == "paid" and accepted_invoice["is_partial_payment_accepted"],
          message=f"token accept-partial-payment: {accept_reply.status_code} {accept_reply.text[:200]}")  # fmt: skip
    refund_reply = await context.http_client.post(
        f"{API_URL}/invoices/{partial_invoice_id}/refunds",
        json={"to_address": payer, "amount": "1"},
        headers=bearer_headers,
    )
    CHECKS.require(
        refund_reply.status_code == 401, message=f"token on the float refund route: {refund_reply.status_code}"
    )
    webhook_change_reply = await context.http_client.post(f"{API_URL}/account/webhook/change-options", json={},
                                                    headers=bearer_headers)  # fmt: skip
    CHECKS.require(
        webhook_change_reply.status_code == 401,
        message=f"token on the webhook change: {webhook_change_reply.status_code}",
    )
    return {"cancelled_invoice_id": cancelled_invoice_id, "accepted_partial_invoice_id": partial_invoice_id}


async def wait_for_token_invoice(
    context: ForkStack,
    *,
    invoice_id: str,
    bearer_headers: dict[str, str],
    condition: Callable[[dict[str, object]], bool],
) -> dict[str, object]:
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while True:
        invoice_reply = await context.http_client.get(f"{API_URL}/invoices/{invoice_id}", headers=bearer_headers)
        CHECKS.require(invoice_reply.status_code == 200, message=f"bearer read: {invoice_reply.status_code}")
        invoice = invoice_reply.json()
        if condition(invoice):
            return invoice
        CHECKS.require(
            time.monotonic() < deadline,
            message=f"{invoice_id}: still {invoice['status']} after {SCENARIO_TIMEOUT_SECONDS} s",
        )
        await asyncio.sleep(1)


async def check_token_payment_link_routes(context: ForkStack, *, bearer_headers: dict[str, str]) -> str:
    """By the token: create a quantity link, list it, read it and close it."""
    create_reply = await context.http_client.post(f"{API_URL}/payment-links", headers=bearer_headers, json={
        "price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "quantity": 2,
        "note": "e2e token link"})  # fmt: skip
    CHECKS.require(
        create_reply.status_code == 201, message=f"token link create: {create_reply.status_code} {create_reply.text}"
    )
    payment_link_id = str(create_reply.json()["id"])
    list_reply = await context.http_client.get(f"{API_URL}/payment-links", headers=bearer_headers)
    listed_ids = [payment_link["id"] for payment_link in list_reply.json()["items"]]
    CHECKS.require(payment_link_id in listed_ids, message=f"token link list: {list_reply.status_code} {listed_ids}")
    read_reply = await context.http_client.get(f"{API_URL}/payment-links/{payment_link_id}", headers=bearer_headers)
    CHECKS.require(read_reply.status_code == 200 and read_reply.json()["slots_left"] == 2,
          message=f"token link read: {read_reply.status_code} {read_reply.text[:200]}")  # fmt: skip
    close_reply = await context.http_client.post(
        f"{API_URL}/payment-links/{payment_link_id}/close", headers=bearer_headers
    )
    CHECKS.require(close_reply.status_code == 200 and close_reply.json()["status"] == "closed",
          message=f"token link close: {close_reply.status_code} {close_reply.text[:200]}")  # fmt: skip
    return payment_link_id


# The webhook's event rule, as backend/app/payments/account_events/webhook_event_scope.py writes it (this script talks
# to the API from outside and cannot import it): keep the prefixes the same as there.
WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE: tuple[str, ...] = ("deposit_address.",)


def is_event_the_webhook_sends(event: dict[str, object]) -> bool:
    return event["invoice_id"] is not None or str(event["type"]).startswith(WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE)


async def check_invoice_callback_delivered(
    context: ForkStack, *, webhook_secret: str, invoice_id: str, callback_path: str
) -> dict[str, object]:
    """``invoice.paid`` reaches the invoice's callback URL (after the receiver's one 500 for its webhook-id, whichever
    copy took it) signed with the account webhook's secret, under the same webhook-id as the account webhook's copy."""

    def select_this_invoice_paid_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
        """The partly paid invoice's own ``invoice.paid`` goes to the webhook too: only this invoice's count."""
        return [record for record in context.webhook_receiver.select_records(records, event_type="invoice.paid")
                if json.loads(str(record["body"]))["data"]["invoice"]["id"] == invoice_id]  # fmt: skip

    def paid_delivered_to_both(records: list[dict[str, object]]) -> bool:
        paid_records = select_this_invoice_paid_records(records)
        return any(
            record["path"] == callback_path and record["answered_status"] == 204 for record in paid_records
        ) and any(
            record["path"] == context.webhook_receiver.path and record["answered_status"] == 204
            for record in paid_records
        )

    records = await context.webhook_receiver.wait_for_records(description="invoice.paid at the callback and the webhook",
                                       condition=paid_delivered_to_both)  # fmt: skip
    webhook_verifier = Webhook(webhook_secret)
    for record in records:
        webhook_verifier.verify(str(record["body"]), dict(record["headers"]))  # type: ignore[call-overload]
    callback_records = [record for record in records if record["path"] == callback_path]
    CHECKS.require(all(json.loads(str(record["body"]))["data"]["invoice"]["id"] == invoice_id for record in callback_records),
          message="a callback for another invoice")  # fmt: skip
    paid_webhook_ids = {str(record["headers"]["webhook-id"])  # type: ignore[index]
                        for record in select_this_invoice_paid_records(records)}  # fmt: skip
    CHECKS.require(len(paid_webhook_ids) == 1, message=f"invoice.paid went out under webhook-ids {paid_webhook_ids}")
    return {"callback_received": [(context.webhook_receiver.read_record_type(record), record["answered_status"])
                                  for record in callback_records],
            "invoice_paid_webhook_id": paid_webhook_ids.pop()}  # fmt: skip


async def scenario_api_token_merchant_routes_and_invoice_callback(context: ForkStack) -> dict[str, object]:
    """A fresh account's API token (2026-10-21): a ``callback_url`` is refused before the account has a webhook and
    taken after; the invoice's answer carries ``return_url``, ``success_url`` and ``callback_url`` (the payer's view no
    callback); paid, ``invoice.paid`` reaches the callback signed with the webhook secret beside the webhook's own copy.
    The token cancels an invoice, accepts a short payment, makes, lists, reads and closes a quantity link and reads
    only invoice events; the float refund and webhook routes still refuse it."""
    payout_address = Account.create().address
    await start_webhook_receiver(context)
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await (await browser.new_context()).new_page()
                await context.passkey_session.add_virtual_authenticator(page)
                await context.passkey_session.sign_up_on_page(page, username=f"e2e_{secrets.token_hex(4)}", payout_address=payout_address)  # fmt: skip
                await page.goto(f"{PUBLIC_BASE_URL}/settings")
                api_token = await AccountSettingsPage(page).make_api_token()
                await AccountSettingsPage(page).close_sheet()
                bearer_headers = {"Authorization": f"Bearer {api_token}"}
                callback_path = f"/hooks/callback?order=e2e-{secrets.token_hex(4)}"
                invoice_fields: dict[str, object] = {
                    "price": {"amount": "5", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]},
                    "note": "e2e callback", "return_url": "https://shop.example/cart",
                    "success_url": "https://shop.example/thanks",
                    "callback_url": f"http://{context.webhook_receiver.container_name}:8080{callback_path}",
                }  # fmt: skip
                no_webhook_reply = await context.http_client.post(f"{API_URL}/invoices", json=invoice_fields,
                                                            headers=bearer_headers)  # fmt: skip
                CHECKS.require(no_webhook_reply.status_code == 409 and no_webhook_reply.json()["code"] == "webhook_not_set",
                      message=f"callback_url with no webhook: {no_webhook_reply.status_code} {no_webhook_reply.text[:200]}")  # fmt: skip
                webhook_secret = await AccountSettingsPage(page).set_webhook(context.webhook_receiver.url)
                await AccountSettingsPage(page).close_sheet()
                bad_callback_reply = await context.http_client.post(
                    f"{API_URL}/invoices", json={**invoice_fields, "callback_url": "ftp://shop.example/hook"},
                    headers=bearer_headers)  # fmt: skip
                CHECKS.require(bad_callback_reply.status_code == 400,
                      message=f"ftp callback_url: {bad_callback_reply.status_code} {bad_callback_reply.text[:200]}")  # fmt: skip
                create_reply = await context.http_client.post(
                    f"{API_URL}/invoices", json=invoice_fields, headers=bearer_headers
                )
                CHECKS.require(
                    create_reply.status_code == 201,
                    message=f"token create: {create_reply.status_code} {create_reply.text}",
                )
                invoice = create_reply.json()
                invoice_id = str(invoice["id"])
                CHECKS.require((invoice["return_url"], invoice["success_url"], invoice["callback_url"])
                      == (invoice_fields["return_url"], invoice_fields["success_url"], invoice_fields["callback_url"]),
                      message=f"account view urls: {invoice['return_url']} {invoice['success_url']} {invoice['callback_url']}")  # fmt: skip
                public_invoice = await context.api.read_public_invoice(invoice_id)
                CHECKS.require(public_invoice["success_url"] == invoice_fields["success_url"]
                      and public_invoice["return_url"] == invoice_fields["return_url"]
                      and "callback_url" not in public_invoice,
                      message=f"public view urls: {sorted(key for key in public_invoice if key.endswith('_url'))}")  # fmt: skip
                action_summary = await check_token_invoice_actions(context, bearer_headers=bearer_headers)
                payment_link_id = await check_token_payment_link_routes(context, bearer_headers=bearer_headers)
                payer = MERCHANT_ROUTES_SCENARIO_PAYER.address
                await context.chain.wait_for_receipt(await context.chain.send_transaction(
                    sender=payer, to=USDC_ADDRESS,
                    data=context.chain.build_erc20_transfer_data(str(invoice["deposit_address"]),
                                                   base_units=context.chain.to_base_units(str(invoice["amount_due"]), decimals=6))))  # fmt: skip
                await wait_for_token_invoice(context, invoice_id=invoice_id, bearer_headers=bearer_headers,
                                       condition=lambda current: current["status"] == "paid")  # fmt: skip
                callback_summary = await check_invoice_callback_delivered(
                    context, webhook_secret=webhook_secret, invoice_id=invoice_id, callback_path=callback_path
                )
                events_reply = await context.http_client.get(f"{API_URL}/events", params={"limit": 200},
                                                       headers=bearer_headers)  # fmt: skip
                CHECKS.require(events_reply.status_code == 200, message=f"token events: {events_reply.status_code}")
                events = events_reply.json()["items"]
                event_pairs = {(event["invoice_id"], event["type"]) for event in events}
                CHECKS.require(all(is_event_the_webhook_sends(event) for event in events),
                      message=f"a token read an event the webhook does not send: {sorted(event_pairs)}")  # fmt: skip
                CHECKS.require((action_summary["cancelled_invoice_id"], "invoice.cancelled") in event_pairs
                      and (invoice_id, "invoice.paid") in event_pairs,
                      message=f"token events: {sorted(event_pairs)}")  # fmt: skip
                return {"invoice_id": invoice_id, "payment_link_id": payment_link_id, **action_summary,
                        **callback_summary, "token_event_count": len(events)}  # fmt: skip
            finally:
                await browser.close()
    finally:
        await context.webhook_receiver.stop()


async def check_unpicked_invoice_names_no_network(context: ForkStack) -> str:
    """Two coins offered: no network, coin, deposit or amount until the pick, only the options in the maker's order;
    after it the invoice names what was picked and offers nothing more. Returns the invoice id."""
    invoice = await context.api.create_invoice(
        amount="5", currency="USD", asset_symbols=["USDC", NATIVE_SYMBOL],
        destination_address=Account.create().address, note="e2e shapes",
    )  # fmt: skip
    invoice_id = str(invoice["id"])
    for view, unpicked in (("account", invoice), ("payer", await context.api.read_public_invoice(invoice_id))):
        CHECKS.require(
            unpicked["status"] == "awaiting_asset", message=f"{view} view before the pick: {unpicked['status']}"
        )
        for field in ("chain", "asset", "deposit_address", "amount_due", "payment_uri"):
            CHECKS.require(
                unpicked[field] is None, message=f"{view} view before the pick: {field} is {unpicked[field]}"
            )
        offered_pairs = [(option["chain"]["id"], option["asset"]["symbol"]) for option in unpicked["payment_options"]]  # ty: ignore[not-iterable]
        CHECKS.require(offered_pairs == [(FORK_CHAIN_KEY, "USDC"), (FORK_CHAIN_KEY, NATIVE_SYMBOL)],
              message=f"{view} view offers {offered_pairs}")  # fmt: skip
        CHECKS.require(unpicked["price"] == {"amount": "5.00", "currency": "USD"} and unpicked["estimated_value"]["usd"] == "5.00",  # ty: ignore[not-subscriptable]
              message=f"{view} view: price {unpicked['price']}, worth {unpicked['estimated_value']}")  # fmt: skip
    pick_reply = await context.api.send_respecting_rate_limit(
        method="POST", url=f"{API_URL}/public/invoices/{invoice_id}/payment-option",
        json={"asset_symbol": "USDC"},
    )  # fmt: skip
    CHECKS.require(
        pick_reply.status_code == 200, message=f"pick USDC: {pick_reply.status_code} {pick_reply.text[:200]}"
    )
    picked = pick_reply.json()
    CHECKS.require(picked["status"] == "awaiting_payment" and picked["chain"]["id"] == FORK_CHAIN_KEY
          and picked["chain"]["evm_chain_id"] == FORK_CHAIN_ID and picked["asset"]["symbol"] == "USDC"
          and picked["deposit_address"] is not None and picked["payment_options"] == [],
          message=f"after the pick: {picked['status']} {picked['chain']} {picked['payment_options']}")  # fmt: skip
    return invoice_id


async def check_payment_link_invoices_are_paged(context: ForkStack) -> dict[str, object]:
    """The link says what it asks, offers and has left, and holds no invoices; its list route gives them newest first,
    one per page, the last page without a cursor. The links' own list pages the same way."""
    payment_link_ids = []
    for note in ("e2e shapes, first link", "e2e shapes, second link"):
        link_reply = await context.api.send_respecting_rate_limit(
            method="POST", url=f"{API_URL}/payment-links", headers=context.api.account_headers,
            json={"price": {"amount": "1", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]},
                  "quantity": 3, "note": note},
        )  # fmt: skip
        CHECKS.require(
            link_reply.status_code == 201, message=f"link create: {link_reply.status_code} {link_reply.text[:200]}"
        )
        payment_link_ids.append(str(link_reply.json()["id"]))
    payment_link_id = payment_link_ids[-1]
    slot_invoice_ids = []
    for _ in range(3):
        slot_reply = await context.api.send_respecting_rate_limit(
            method="POST", url=f"{API_URL}/public/payment-links/{payment_link_id}/invoices",
            json={"chain_id": FORK_CHAIN_KEY, "asset_symbol": "USDC"},
        )  # fmt: skip
        CHECKS.require(slot_reply.status_code == 201, message=f"slot: {slot_reply.status_code} {slot_reply.text[:200]}")
        slot_invoice_ids.append(str(slot_reply.json()["id"]))
    link_reply = await context.http_client.get(
        f"{API_URL}/payment-links/{payment_link_id}", headers=context.api.account_headers
    )
    CHECKS.require(
        link_reply.status_code == 200, message=f"link read: {link_reply.status_code} {link_reply.text[:200]}"
    )
    payment_link = link_reply.json()
    offered_pairs = [(option["chain"]["id"], option["asset"]["symbol"]) for option in payment_link["payment_options"]]
    CHECKS.require(payment_link["slots_left"] == 0 and payment_link["price"] == {"amount": "1.00", "currency": "USD"}
          and offered_pairs == [(FORK_CHAIN_KEY, "USDC")], message=f"link read: {payment_link}")  # fmt: skip
    CHECKS.require("invoices" not in payment_link, message="the link's own answer holds its invoices")
    listed_invoices = await context.api.read_list_pages(
        f"/payment-links/{payment_link_id}/invoices", headers=context.api.account_headers, limit=1, page_count=4
    )
    CHECKS.require([invoice["id"] for invoice in listed_invoices] == slot_invoice_ids[::-1],
          message=f"the link's invoices {[invoice['id'] for invoice in listed_invoices]}, made {slot_invoice_ids}")  # fmt: skip
    CHECKS.require(
        all(invoice["payment_link_id"] == payment_link_id for invoice in listed_invoices),
        message="an invoice of another link",
    )
    newest_links = await context.api.read_list_pages(
        "/payment-links", headers=context.api.account_headers, limit=1, page_count=2
    )
    CHECKS.require([payment_link["id"] for payment_link in newest_links] == payment_link_ids[::-1],
          message=f"the newest links {[payment_link['id'] for payment_link in newest_links]}, made {payment_link_ids}")  # fmt: skip
    for closed_link_id in payment_link_ids:
        close_reply = await context.api.send_respecting_rate_limit(
            method="POST", url=f"{API_URL}/payment-links/{closed_link_id}/close",
            headers=context.api.account_headers,
        )  # fmt: skip
        CHECKS.require(
            close_reply.status_code == 200, message=f"link close: {close_reply.status_code} {close_reply.text[:200]}"
        )
    return {"payment_link_id": payment_link_id, "link_invoice_ids": slot_invoice_ids}


async def check_unknown_request_fields_refused(context: ForkStack, *, invoice_id: str) -> list[str]:
    """Each body would be taken without its one field the API does not know: 400 naming that field, nothing made or
    changed by a request that says something the API would not have done."""
    price: dict[str, object] = {"amount": "1", "currency": "USD"}
    creation_fields: dict[str, object] = {"price": price, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}}
    refused_requests: list[tuple[str, str, dict[str, object], str]] = [
        ("POST", "/invoices", {**creation_fields, "amount": "1"}, "amount"),
        ("POST", "/invoices", {**creation_fields, "currency": "USD"}, "currency"),
        ("POST", "/invoices", {**creation_fields, "chain": FORK_CHAIN_KEY}, "chain"),
        ("POST", "/invoices", {**creation_fields, "assets": ["USDC"]}, "assets"),
        ("POST", "/invoices", {**creation_fields, "accuracy_percent": "1"}, "accuracy_percent"),
        ("POST", "/invoices", {**creation_fields, "refresh_expired": True}, "refresh_expired"),
        ("POST", "/invoices", {**creation_fields, "price": {**price, "amount_usd": "1"}}, "price.amount_usd"),
        ("POST", "/public/invoices", {**creation_fields, "amount_usd": "1"}, "amount_usd"),
        ("POST", "/payment-links", {**creation_fields, "quantity": 1, "chains": [FORK_CHAIN_KEY]}, "chains"),
        ("POST", "/schedules", {**creation_fields, "interval": "daily", "assets_by_chain": {}}, "assets_by_chain"),
        ("POST", "/deposit-addresses", {"customer_reference": "e2e-shapes", "chain": FORK_CHAIN_KEY}, "chain"),
        ("POST", f"/public/invoices/{invoice_id}/payment-option", {"asset_symbol": "USDC", "asset": "USDC"}, "asset"),
        ("POST", f"/invoices/{invoice_id}/refunds",
         {"to_address": DEV_ADDRESSES[0], "amount": "1", "sender": DEV_ADDRESSES[0]}, "sender"),
        ("PATCH", "/account", {"accuracy_percent_by_chain": {FORK_CHAIN_KEY: "1"}}, "accuracy_percent_by_chain"),
        ("PATCH", "/account", {"chain_settings": {FORK_CHAIN_KEY: {"accuracy_percent": "1"}}},
         f"chain_settings.{FORK_CHAIN_KEY}.accuracy_percent"),
    ]  # fmt: skip
    refusals = []
    for method, path, request_body, refused_field in refused_requests:
        reply = await context.api.send_respecting_rate_limit(
            method=method, url=f"{API_URL}{path}", json=request_body, headers=context.api.account_headers
        )
        refusal = reply.json()
        CHECKS.require(reply.status_code == 400 and refusal["code"] == "validation_error"
              and refusal["message"] == f"{refused_field}: invalid value",
              message=f"{method} {path} with {refused_field}: {reply.status_code} {reply.text[:200]}")  # fmt: skip
        refusals.append(f"{path} {refused_field}")
    return refusals


async def scenario_request_and_list_shapes(context: ForkStack) -> dict[str, object]:
    """What a client gets wrong most easily: an unpicked invoice's empty network and coin, paged lists, and a request
    field the API does not know."""
    invoice_id = await check_unpicked_invoice_names_no_network(context)
    link_summary = await check_payment_link_invoices_are_paged(context)
    refused_fields = await check_unknown_request_fields_refused(context, invoice_id=invoice_id)
    return {"invoice_id": invoice_id, **link_summary, "refused_fields": refused_fields}


class PolygonForkScenarios:
    """This flow's own scenarios, then the ones of the scenario modules it runs after them."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(
            *HARNESS_ACCOUNTS,
            API_TOKEN_SCENARIO_PAYER,
            DISCORD_SCENARIO_PAYER,
            FROZEN_TOKEN_SCENARIO_PAYER,
            LAPSED_FROZEN_TOKEN_SCENARIO_PAYER,
            REFRESH_SCENARIO_PAYER,
            MERCHANT_ROUTES_SCENARIO_PAYER,
        )

    def scenarios(self) -> Scenarios:
        return {
            "scenario_reconcile_alerts_and_watcher_health": partial(
                scenario_reconcile_alerts_and_watcher_health, self.stack
            ),
            "scenario_usdc_paid_exactly": partial(scenario_usdc_paid_exactly, self.stack),
            "scenario_eur_underpaid_then_topped_up": partial(scenario_eur_underpaid_then_topped_up, self.stack),
            "scenario_overpaid_then_refunded": partial(scenario_overpaid_then_refunded, self.stack),
            "scenario_expired_then_paid_late": partial(scenario_expired_then_paid_late, self.stack),
            "scenario_third_party_sweep": partial(scenario_third_party_sweep, self.stack),
            "scenario_payment_reorged_out_before_finality": partial(
                scenario_payment_reorged_out_before_finality, self.stack
            ),
            "scenario_refund_attempt_abandoned": partial(scenario_refund_attempt_abandoned, self.stack),
            "scenario_refund_beyond_the_float_waits_while_sweeps_go_on": partial(
                scenario_refund_beyond_the_float_waits_while_sweeps_go_on, self.stack
            ),
            "scenario_refund_to_an_eip7702_account": partial(scenario_refund_to_an_eip7702_account, self.stack),
            "scenario_operator_out_of_gas_sweep_waits": partial(scenario_operator_out_of_gas_sweep_waits, self.stack),
            "scenario_underpaid_refund_only_after_the_payment_window": partial(
                scenario_underpaid_refund_only_after_the_payment_window, self.stack
            ),
            "scenario_three_inputs_then_the_rest_refunded": partial(
                scenario_three_inputs_then_the_rest_refunded, self.stack
            ),
            "scenario_accept_partial_after_a_third_party_sweep": partial(
                scenario_accept_partial_after_a_third_party_sweep, self.stack
            ),
            "scenario_paid_inside_the_quote_final_after_it": partial(
                scenario_paid_inside_the_quote_final_after_it, self.stack
            ),
            "scenario_token_payment_reorged_to_another_log_index": partial(
                scenario_token_payment_reorged_to_another_log_index, self.stack
            ),
            "scenario_refunds_wait_for_a_price_then_go_once": partial(
                scenario_refunds_wait_for_a_price_then_go_once, self.stack
            ),
            "scenario_stray_payment_past_the_block_scan_then_attributed": partial(
                scenario_stray_payment_past_the_block_scan_then_attributed, self.stack
            ),
            "scenario_refund_final_applied_once_after_a_failed_resolve": partial(
                scenario_refund_final_applied_once_after_a_failed_resolve, self.stack
            ),
            "scenario_refund_needs_owner_applied_once_after_a_failed_resolve": partial(
                scenario_refund_needs_owner_applied_once_after_a_failed_resolve, self.stack
            ),
            "scenario_sweep_failure_applied_once_after_a_failed_resolve": partial(
                scenario_sweep_failure_applied_once_after_a_failed_resolve, self.stack
            ),
            "scenario_deposit_recovered_after_its_invoice_row_is_lost": partial(
                scenario_deposit_recovered_after_its_invoice_row_is_lost, self.stack
            ),
            "scenario_api_token_invoice_paid_with_signed_webhook": partial(
                scenario_api_token_invoice_paid_with_signed_webhook, self.stack
            ),
            "scenario_discord_messages_for_invoice_events": partial(
                scenario_discord_messages_for_invoice_events, self.stack
            ),
            "scenario_frozen_token_skipped_by_hand": partial(scenario_frozen_token_skipped_by_hand, self.stack),
            "scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late": partial(
                scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late, self.stack
            ),
            "scenario_refreshed_order_paid_and_late_money_on_the_old_deposit": partial(
                scenario_refreshed_order_paid_and_late_money_on_the_old_deposit, self.stack
            ),
            "scenario_api_token_merchant_routes_and_invoice_callback": partial(
                scenario_api_token_merchant_routes_and_invoice_callback, self.stack
            ),
            "scenario_request_and_list_shapes": partial(scenario_request_and_list_shapes, self.stack),
            **OperatorKeyScenarios(self.stack).scenarios(),
            **MerchantOperationsScenarios(self.stack).scenarios(),
            **StaticDepositAddressScenarios(self.stack).scenarios(),
            **InvoiceScheduleScenarios(self.stack).scenarios(),
        }


async def main() -> int:
    command = FlowCommand(flow_name="polygon_fork_flow", description=(__doc__ or "").splitlines()[0])
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    scenarios = command.select_scenarios(PolygonForkScenarios(stack).scenarios(), scenario_names=options.scenario_names)
    return await stack.run_scenarios(scenarios)


if __name__ == "__main__":
    sys.exit(uvloop.run(main()))
