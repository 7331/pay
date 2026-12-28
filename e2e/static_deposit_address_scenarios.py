"""Fork e2e scenario for static deposit addresses (PLAN.md section 17),
run by ``polygon_fork_flow.py`` after its own and alone with ``--scenario scenario_static_deposit_address``:

- A fresh account's server (API token) creates a customer's address twice and gets the same one; the prefix list
  finds it; its stored salt is the domain-separated HMAC of (account, chain, customer reference) under the stack's
  ``PAY_INVOICE_SALT_SEED``.
- 5 USDC to it is credited once at 5.00 USD with its sender and transaction, swept to the payout address, and
  ``deposit_address.payment_received`` arrives signed at the webhook; the token's ``GET /events`` lists it too.
- Moved to the cold scan tier (made and last paid over a day ago, by SQL), a 2 USDC payment is still found by the cold
  pass (every 20 s on the fork, chains.toml) and credited, and the address is back in the hot tier
  (``last_received_at`` recent).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
import hmac
import json
import re
import secrets
import time

from eth_account import Account
from flow_checks import FlowChecks
from flow_command import Scenarios
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from stack_addresses import StackAddresses
from standardwebhooks import Webhook
from static_deposit_addresses import StaticDepositAddresses

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
API_URL = ADDRESSES.api_url
FORK_CHAIN_KEY = NETWORK.chain_key
USDC_BASE_UNITS = NETWORK.usdc_base_units

STATIC_DEPOSIT_SCENARIO_PAYER = Account.create()
# backend/app/payments/static_deposit_addresses/deposit_salts.py's domain prefix.
STATIC_DEPOSIT_SALT_DOMAIN = b"pay-7331 static deposit address v1\x00"
STATIC_DEPOSIT_ADDRESS_ID_PATTERN = re.compile(r"sda_[1-9A-HJ-NP-Za-km-z]{22}")
# Older than the hot window (chains.toml's default ``static_deposit_hot_window_seconds``, one day).
COLD_TIER_AGE = timedelta(days=2)
# The second payment is read by a cold pass, so the address's last receipt is at most this old afterwards.
RECENT_RECEIPT_AGE = timedelta(minutes=10)


def derive_static_deposit_salt_hex(seed_hex: str, *, account_id: int, chain_key: str, customer_reference: str) -> str:
    """backend/app/payments/static_deposit_addresses/deposit_salts.py, written out again so the scenario checks it."""
    message = STATIC_DEPOSIT_SALT_DOMAIN
    for field in (str(account_id), chain_key, customer_reference):
        encoded = field.encode("utf-8")
        message += len(encoded).to_bytes(2, "big") + encoded
    return hmac.digest(bytes.fromhex(seed_hex), message, "sha256").hex()


def check_static_deposit_address_id(static_deposit_address_id: str) -> str:
    """The id as SQL may hold it: only a well-formed ``sda_`` id goes into a statement."""
    if STATIC_DEPOSIT_ADDRESS_ID_PATTERN.fullmatch(static_deposit_address_id) is None:
        raise AssertionError(f"not a static deposit address id: {static_deposit_address_id!r}")
    return static_deposit_address_id


async def wait_for_usdc_balance(context: ForkStack, *, address: str, base_units: int, description: str) -> None:
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while await context.chain.read_usdc_balance(address) != base_units:
        if time.monotonic() > deadline:
            raise AssertionError(f"{description}: {await context.chain.read_usdc_balance(address)} USDC base units, "
                                  f"expected {base_units}")  # fmt: skip
        await asyncio.sleep(2)


async def count_static_deposit_events(context: ForkStack, *, static_deposit_address_id: str, event_type: str) -> int:
    checked_id = check_static_deposit_address_id(static_deposit_address_id)
    return int(await context.database.run_sql("SELECT count(*) FROM account_events WHERE invoice_id IS NULL "  # noqa: S608
                                f"AND event_type = '{event_type}' "
                                f"AND data->'deposit_address'->>'id' = '{checked_id}'"))  # fmt: skip


async def wait_for_static_deposit_events(
    context: ForkStack, *, static_deposit_address_id: str, event_type: str, count: int
) -> None:
    deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
    while (
        await count_static_deposit_events(
            context, static_deposit_address_id=static_deposit_address_id, event_type=event_type
        )
        < count
    ):
        if time.monotonic() > deadline:
            raise AssertionError(
                f"{static_deposit_address_id}: not {count} {event_type} in {SCENARIO_TIMEOUT_SECONDS} s"
            )
        await asyncio.sleep(2)


async def create_customer_address_twice(
    context: ForkStack, *, bearer_headers: dict[str, str], customer_reference: str, payout_address: str
) -> dict[str, object]:
    """The same address both times, listed by its prefix, its salt the HMAC; returns the address."""
    creation_fields = {"customer_reference": customer_reference, "chain_id": FORK_CHAIN_KEY, "asset_symbols": ["USDC"]}
    first_reply = await context.http_client.post(
        f"{API_URL}/deposit-addresses", json=creation_fields, headers=bearer_headers
    )
    CHECKS.require(
        first_reply.status_code == 201, message=f"static address create: {first_reply.status_code} {first_reply.text}"
    )
    static_deposit_address = first_reply.json()
    static_deposit_address_id = check_static_deposit_address_id(str(static_deposit_address["id"]))
    repeat_reply = await context.http_client.post(
        f"{API_URL}/deposit-addresses", json=creation_fields, headers=bearer_headers
    )
    CHECKS.require(repeat_reply.status_code == 201 and repeat_reply.json()["id"] == static_deposit_address_id
          and repeat_reply.json()["address"] == static_deposit_address["address"],
          message=f"repeated create: {repeat_reply.status_code} {repeat_reply.text[:200]}, expected the same address")  # fmt: skip
    CHECKS.require(static_deposit_address["destination_address"] == payout_address
          and static_deposit_address["asset_symbols"] == ["USDC"] and static_deposit_address["payments"] == [],
          message=f"created: {static_deposit_address}")  # fmt: skip
    listed = (await context.http_client.get(f"{API_URL}/deposit-addresses",
                                     params={"customer_reference_prefix": customer_reference[:12]},
                                     headers=bearer_headers)).json()  # fmt: skip
    CHECKS.require([row["id"] for row in listed["items"]] == [static_deposit_address_id],
          message=f"prefix list: {listed}")  # fmt: skip
    account_id = int(await context.database.run_sql("SELECT account_id FROM static_deposit_addresses "  # noqa: S608
                                      f"WHERE id = '{static_deposit_address_id}'"))  # fmt: skip
    stored_salt_hex = await context.database.run_sql("SELECT encode(deposit_salt, 'hex') FROM static_deposit_addresses "  # noqa: S608
                                       f"WHERE id = '{static_deposit_address_id}'")  # fmt: skip
    CHECKS.require(stored_salt_hex == derive_static_deposit_salt_hex(
        context.environment.read_setting("PAY_INVOICE_SALT_SEED"), account_id=account_id,
        chain_key=FORK_CHAIN_KEY, customer_reference=customer_reference),
        message="the stored salt is not the domain-separated HMAC of (account, chain, customer reference)")  # fmt: skip
    return static_deposit_address


async def check_payment_webhook_and_token_events(
    context: ForkStack,
    *,
    webhook_secret: str,
    bearer_headers: dict[str, str],
    static_deposit_address_id: str,
    payment_hash: str,
) -> None:
    """``deposit_address.payment_received`` signed at the receiver, and in the token's ``GET /events``. Only this
    address's records count: an earlier scenario's retried delivery can land on this receiver too."""

    def select_this_address_payment_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
        return [record for record in context.webhook_receiver.select_records(records, event_type="deposit_address.payment_received")
                if json.loads(str(record["body"]))["data"]["deposit_address"]["id"]
                == static_deposit_address_id]  # fmt: skip

    records = await context.webhook_receiver.wait_for_records(description="deposit_address.payment_received delivered",
        condition=lambda records: [record["answered_status"]
                                   for record in select_this_address_payment_records(records)] == [204])  # fmt: skip
    received_record = select_this_address_payment_records(records)[0]
    Webhook(webhook_secret).verify(str(received_record["body"]), dict(received_record["headers"]))  # type: ignore[call-overload]
    webhook_data = json.loads(str(received_record["body"]))["data"]
    CHECKS.require(webhook_data["deposit_address"]["id"] == static_deposit_address_id
          and webhook_data["payment"]["value_usd"] == "5.00"
          and str(webhook_data["payment"]["transaction_hash"]).lower() == payment_hash.lower(),
          message=f"deposit_address.payment_received data: {webhook_data}")  # fmt: skip
    events_reply = await context.http_client.get(f"{API_URL}/events", params={"limit": 200}, headers=bearer_headers)
    CHECKS.require(
        events_reply.status_code == 200, message=f"token events: {events_reply.status_code} {events_reply.text[:200]}"
    )
    static_events = [
        event for event in events_reply.json()["items"]
        if event["invoice_id"] is None and str(event["type"]).startswith("deposit_address.")
    ]  # fmt: skip
    CHECKS.require(any(event["type"] == "deposit_address.payment_received"
              and event["data"]["deposit_address"]["id"] == static_deposit_address_id  # type: ignore[index]
              for event in static_events),
          message=f"token events: {[event['type'] for event in static_events]}")  # fmt: skip


async def move_to_cold_tier(context: ForkStack, *, static_deposit_address_id: str) -> None:
    """Made and last paid over a day ago: only the cold pass reads it now."""
    checked_id = check_static_deposit_address_id(static_deposit_address_id)
    age_seconds = int(COLD_TIER_AGE.total_seconds())
    await context.database.run_sql(f"UPDATE static_deposit_addresses SET created_at = now() - interval '{age_seconds} seconds', "  # noqa: S608
                     f"last_received_at = now() - interval '{age_seconds} seconds' WHERE id = '{checked_id}'")  # fmt: skip


async def read_last_received_at(context: ForkStack, *, static_deposit_address_id: str) -> datetime:
    checked_id = check_static_deposit_address_id(static_deposit_address_id)
    epoch_text = await context.database.run_sql("SELECT extract(epoch FROM last_received_at) FROM static_deposit_addresses "  # noqa: S608
                                  f"WHERE id = '{checked_id}'")  # fmt: skip
    return datetime.fromtimestamp(float(epoch_text), tz=UTC)


async def scenario_static_deposit_address(context: ForkStack) -> dict[str, object]:
    """The module docstring's steps, on a fresh account."""
    payout_address = Account.create().address
    payer = STATIC_DEPOSIT_SCENARIO_PAYER.address
    customer_reference = f"customer-77-{secrets.token_hex(4)}"
    await context.webhook_receiver.start(receiver_environment={})
    try:
        merchant = await context.sign_up_merchant(payout_address)
        webhook_secret, bearer_headers = merchant.webhook_secret, merchant.bearer_headers
        addresses = StaticDepositAddresses(context, bearer_headers=bearer_headers)
        static_deposit_address = await create_customer_address_twice(
            context, bearer_headers=bearer_headers, customer_reference=customer_reference, payout_address=payout_address
        )
        static_deposit_address_id = str(static_deposit_address["id"])
        deposit_address = str(static_deposit_address["address"])
        first_payment_base_units = 5 * USDC_BASE_UNITS
        second_payment_base_units = 2 * USDC_BASE_UNITS
        await context.chain.fund_with_usdc(payer, base_units=first_payment_base_units + second_payment_base_units)
        first_payment_hash = await addresses.pay_usdc(deposit_address, payer=payer, base_units=first_payment_base_units)  # fmt: skip
        credited = await addresses.wait_for_address(
            static_deposit_address_id, description="credited payment",
            condition=lambda address: address["payment_count"] == 1)  # fmt: skip
        payment = credited["payments"][0]  # type: ignore[index]
        CHECKS.require(payment["is_credited"] is True and payment["amount"] == "5" and payment["value_usd"] == "5.00"
              and payment["asset_symbol"] == "USDC" and str(payment["transaction_hash"]).lower() == first_payment_hash.lower()
              and payment["from_address"] == payer and credited["total_received_usd"] == "5.00",
              message=f"credited payment: {payment}, total_received_usd {credited['total_received_usd']}")  # fmt: skip
        await wait_for_usdc_balance(
            context, address=payout_address, base_units=first_payment_base_units, description="first sweep"
        )
        await wait_for_static_deposit_events(
            context, static_deposit_address_id=static_deposit_address_id, event_type="deposit_address.swept", count=1
        )
        await check_payment_webhook_and_token_events(
            context, webhook_secret=webhook_secret, bearer_headers=bearer_headers,
            static_deposit_address_id=static_deposit_address_id, payment_hash=first_payment_hash,
        )  # fmt: skip
        await move_to_cold_tier(context, static_deposit_address_id=static_deposit_address_id)
        CHECKS.require(datetime.now(UTC) - await read_last_received_at(context, static_deposit_address_id=static_deposit_address_id) > COLD_TIER_AGE / 2,
              message="the address did not move to the cold tier")  # fmt: skip
        cold_payment_hash = await addresses.pay_usdc(deposit_address, payer=payer, base_units=second_payment_base_units)  # fmt: skip
        after_cold_payment = await addresses.wait_for_address(
            static_deposit_address_id, description="cold tier payment",
            condition=lambda address: address["payment_count"] == 2)  # fmt: skip
        cold_payment = after_cold_payment["payments"][0]  # type: ignore[index]
        CHECKS.require(cold_payment["is_credited"] is True and cold_payment["value_usd"] == "2.00"
              and str(cold_payment["transaction_hash"]).lower() == cold_payment_hash.lower()
              and after_cold_payment["total_received_usd"] == "7.00",
              message=f"cold tier payment: {cold_payment}, total_received_usd {after_cold_payment['total_received_usd']}")  # fmt: skip
        last_received_age = datetime.now(UTC) - await read_last_received_at(
            context, static_deposit_address_id=static_deposit_address_id
        )
        CHECKS.require(last_received_age < RECENT_RECEIPT_AGE,
              message=f"last_received_at is {last_received_age} old after a payment: the address is not hot again")  # fmt: skip
        await wait_for_usdc_balance(context, address=payout_address, base_units=first_payment_base_units + second_payment_base_units,
                              description="sweep of the cold tier payment")  # fmt: skip
        await wait_for_static_deposit_events(
            context, static_deposit_address_id=static_deposit_address_id, event_type="deposit_address.swept", count=2
        )
        payment_received_events = await count_static_deposit_events(
            context, static_deposit_address_id=static_deposit_address_id, event_type="deposit_address.payment_received"
        )
        CHECKS.require(
            payment_received_events == 2, message=f"{payment_received_events} payment_received events, expected 2"
        )
        records = await context.webhook_receiver.read_records()
        return {"static_deposit_address_id": static_deposit_address_id, "deposit_address": deposit_address,
                "first_payment_tx_hash": first_payment_hash, "cold_tier_payment_tx_hash": cold_payment_hash,
                "last_received_age_seconds": round(last_received_age.total_seconds()),
                "destination_usdc_base_units": await context.chain.read_usdc_balance(payout_address),
                "received": [(context.webhook_receiver.read_record_type(record), record["answered_status"]) for record in records]}  # fmt: skip
    finally:
        await context.webhook_receiver.stop()


class StaticDepositAddressScenarios:
    """The scenario of a customer's static deposit address."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(STATIC_DEPOSIT_SCENARIO_PAYER)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_static_deposit_address": partial(scenario_static_deposit_address, self.stack),
        }
