"""Fork e2e scenario for static deposit addresses,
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
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import hmac
import re
import secrets
import time

from eth_account import Account
from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from json_documents import JSONDocuments

# The domain prefix in backend/app/payments/static_deposit_addresses/service.py.
STATIC_DEPOSIT_SALT_DOMAIN = b"pay-7331 static deposit address v1\x00"
STATIC_DEPOSIT_ADDRESS_ID_PATTERN = re.compile(r"sda_[1-9A-HJ-NP-Za-km-z]{22}")
# Older than the hot window (chains.toml's default ``static_deposit_hot_window_seconds``, one day).
COLD_TIER_AGE = timedelta(days=2)
# The second payment is read by a cold pass, so the address's last receipt is at most this old afterwards.
RECENT_RECEIPT_AGE = timedelta(minutes=10)
DOCUMENTED_CUSTOMER_REFERENCE = "customer-77"


class StaticDepositAddresses:
    """Reads and pays the static addresses of the account whose bearer headers it is given."""

    def __init__(self, stack: ForkStack, *, bearer_headers: dict[str, str]) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.bearer_headers = bearer_headers
        self.url = f"{stack.api.url}/deposit-addresses"

    async def wait_for_address(
        self, static_deposit_address_id: str, *, description: str, condition: Callable[[dict[str, object]], bool]
    ) -> dict[str, object]:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while True:
            reply = await self.stack.http_client.get(
                f"{self.url}/{static_deposit_address_id}", headers=self.bearer_headers
            )
            self.checks.require(
                reply.status_code == 200, message=f"static address read: {reply.status_code} {reply.text[:200]}"
            )
            if condition(static_deposit_address := reply.json()):
                return static_deposit_address
            if time.monotonic() > deadline:
                self.stack.log.write("timeout", waiting_for=description, static_deposit_address=static_deposit_address)
                raise AssertionError(f"{static_deposit_address_id}: no {description} in {SCENARIO_TIMEOUT_SECONDS} s")
            await asyncio.sleep(2)

    async def capture_docs_requests(self, *, payer_address: str) -> dict[str, object]:
        """The docs' customer address requests as their examples send them: create, read once a 5 USDC payment is
        credited, list by prefix. The payer holds the USDC."""
        network = self.stack.chain.network
        create_reply = await self.stack.http_client.post(
            self.url,
            json={"customer_reference": DOCUMENTED_CUSTOMER_REFERENCE, "chain_id": network.chain_key,
                  "asset_symbols": ["USDC"]},
            headers=self.bearer_headers,
        )  # fmt: skip
        self.checks.require(
            create_reply.status_code == 201,
            message=f"docs static create: {create_reply.status_code} {create_reply.text[:200]}",
        )
        static_deposit_address = create_reply.json()
        await self.stack.chain.pay_usdc(
            str(static_deposit_address["address"]), sender=payer_address, base_units=5 * network.usdc_base_units
        )
        credited = await self.wait_for_address(
            str(static_deposit_address["id"]),
            description="docs credited payment",
            condition=lambda address: address["payment_count"] == 1,
        )
        list_reply = await self.stack.http_client.get(
            self.url, params={"customer_reference_prefix": "customer-"}, headers=self.bearer_headers
        )
        self.checks.require(
            list_reply.status_code == 200, message=f"docs static list: {list_reply.status_code} {list_reply.text[:200]}"
        )
        return {
            "create_deposit_address": static_deposit_address,
            "read_deposit_address": credited,
            "list_deposit_addresses": list_reply.json(),
        }


class StaticDepositAddressScenarios:
    """The scenario of a customer's static deposit address."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.database = stack.database
        self.network = stack.chain.network
        self.documents = JSONDocuments()
        self.payer = stack.accounts.create()

    async def scenario_static_deposit_address(self) -> dict[str, object]:
        """The module docstring's steps, on a fresh account."""
        payout_address = Account.create().address
        payer = self.payer.address
        customer_reference = f"customer-77-{secrets.token_hex(4)}"
        webhook_receiver = self.stack.webhook_receiver
        await webhook_receiver.start(receiver_environment={})
        try:
            merchant = await self.stack.sign_up_merchant(payout_address)
            addresses = StaticDepositAddresses(self.stack, bearer_headers=merchant.bearer_headers)
            static_deposit_address = await self.create_customer_address_twice(
                customer_reference, bearer_headers=merchant.bearer_headers, payout_address=payout_address
            )
            static_deposit_address_id = str(static_deposit_address["id"])
            deposit_address = str(static_deposit_address["address"])
            first_payment_base_units = 5 * self.network.usdc_base_units
            second_payment_base_units = 2 * self.network.usdc_base_units
            await self.stack.chain.fund_with_usdc(
                payer, base_units=first_payment_base_units + second_payment_base_units
            )
            first_payment_hash = await self.stack.chain.pay_usdc(
                deposit_address, sender=payer, base_units=first_payment_base_units
            )
            credited = await addresses.wait_for_address(
                static_deposit_address_id,
                description="credited payment",
                condition=lambda address: address["payment_count"] == 1,
            )
            payment = self.documents.read_object(credited, "payments", 0)
            self.checks.require(
                payment["is_credited"] is True
                and payment["amount"] == "5"
                and payment["value_usd"] == "5.00"
                and payment["asset_symbol"] == "USDC"
                and str(payment["transaction_hash"]).lower() == first_payment_hash.lower()
                and payment["from_address"] == payer
                and credited["total_received_usd"] == "5.00",
                message=f"credited payment: {payment}, total_received_usd {credited['total_received_usd']}",
            )
            await self.wait_for_usdc_balance(
                payout_address, base_units=first_payment_base_units, description="first sweep"
            )
            await self.wait_for_events(static_deposit_address_id, event_type="deposit_address.swept", count=1)
            await self.check_payment_webhook(
                static_deposit_address_id, webhook_secret=merchant.webhook_secret, payment_hash=first_payment_hash
            )
            await self.check_token_events(static_deposit_address_id, bearer_headers=merchant.bearer_headers)
            await self.move_to_cold_tier(static_deposit_address_id)
            self.checks.require(
                datetime.now(UTC) - await self.read_last_received_at(static_deposit_address_id) > COLD_TIER_AGE / 2,
                message="the address did not move to the cold tier",
            )
            cold_payment_hash = await self.stack.chain.pay_usdc(
                deposit_address, sender=payer, base_units=second_payment_base_units
            )
            after_cold_payment = await addresses.wait_for_address(
                static_deposit_address_id,
                description="cold tier payment",
                condition=lambda address: address["payment_count"] == 2,
            )
            cold_payment = self.documents.read_object(after_cold_payment, "payments", 0)
            self.checks.require(
                cold_payment["is_credited"] is True
                and cold_payment["value_usd"] == "2.00"
                and str(cold_payment["transaction_hash"]).lower() == cold_payment_hash.lower()
                and after_cold_payment["total_received_usd"] == "7.00",
                message=f"cold tier payment: {cold_payment}, "
                f"total_received_usd {after_cold_payment['total_received_usd']}",
            )
            last_received_age = datetime.now(UTC) - await self.read_last_received_at(static_deposit_address_id)
            self.checks.require(
                last_received_age < RECENT_RECEIPT_AGE,
                message=f"last_received_at is {last_received_age} old after a payment: the address is not hot again",
            )
            await self.wait_for_usdc_balance(
                payout_address,
                base_units=first_payment_base_units + second_payment_base_units,
                description="sweep of the cold tier payment",
            )
            await self.wait_for_events(static_deposit_address_id, event_type="deposit_address.swept", count=2)
            payment_received_events = await self.count_events(
                static_deposit_address_id, event_type="deposit_address.payment_received"
            )
            self.checks.require(
                payment_received_events == 2, message=f"{payment_received_events} payment_received events, expected 2"
            )
            records = await webhook_receiver.read_records()
            return {
                "static_deposit_address_id": static_deposit_address_id,
                "deposit_address": deposit_address,
                "first_payment_tx_hash": first_payment_hash,
                "cold_tier_payment_tx_hash": cold_payment_hash,
                "last_received_age_seconds": round(last_received_age.total_seconds()),
                "destination_usdc_base_units": await self.stack.chain.read_usdc_balance(payout_address),
                "received": [
                    (webhook_receiver.read_record_type(record), record["answered_status"]) for record in records
                ],
            }
        finally:
            await webhook_receiver.stop()

    async def create_customer_address_twice(
        self, customer_reference: str, *, bearer_headers: dict[str, str], payout_address: str
    ) -> dict[str, object]:
        """The same address both times, listed by its prefix, its salt the HMAC; returns the address."""
        url = f"{self.stack.api.url}/deposit-addresses"
        creation_fields = {
            "customer_reference": customer_reference,
            "chain_id": self.network.chain_key,
            "asset_symbols": ["USDC"],
        }
        first_reply = await self.stack.http_client.post(url, json=creation_fields, headers=bearer_headers)
        self.checks.require(
            first_reply.status_code == 201,
            message=f"static address create: {first_reply.status_code} {first_reply.text}",
        )
        static_deposit_address = first_reply.json()
        static_deposit_address_id = self.check_address_id(str(static_deposit_address["id"]))
        repeat_reply = await self.stack.http_client.post(url, json=creation_fields, headers=bearer_headers)
        self.checks.require(
            repeat_reply.status_code == 201
            and repeat_reply.json()["id"] == static_deposit_address_id
            and repeat_reply.json()["address"] == static_deposit_address["address"],
            message=f"repeated create: {repeat_reply.status_code} {repeat_reply.text[:200]}, expected the same address",
        )
        self.checks.require(
            static_deposit_address["destination_address"] == payout_address
            and static_deposit_address["asset_symbols"] == ["USDC"]
            and static_deposit_address["payments"] == [],
            message=f"created: {static_deposit_address}",
        )
        list_reply = await self.stack.http_client.get(
            url, params={"customer_reference_prefix": customer_reference[:12]}, headers=bearer_headers
        )
        listed = list_reply.json()
        self.checks.require(
            [row["id"] for row in listed["items"]] == [static_deposit_address_id], message=f"prefix list: {listed}"
        )
        account_id = int(
            await self.database.run_sql(
                "SELECT account_id FROM static_deposit_addresses "  # noqa: S608
                f"WHERE id = '{static_deposit_address_id}'"
            )
        )
        stored_salt_hex = await self.database.run_sql(
            "SELECT encode(deposit_salt, 'hex') FROM static_deposit_addresses "  # noqa: S608
            f"WHERE id = '{static_deposit_address_id}'"
        )
        expected_salt_hex = self.derive_salt_hex(
            self.stack.environment.read_setting("PAY_INVOICE_SALT_SEED"),
            account_id=account_id,
            chain_key=self.network.chain_key,
            customer_reference=customer_reference,
        )
        self.checks.require(
            stored_salt_hex == expected_salt_hex,
            message="the stored salt is not the domain-separated HMAC of (account, chain, customer reference)",
        )
        return static_deposit_address

    def derive_salt_hex(self, seed_hex: str, *, account_id: int, chain_key: str, customer_reference: str) -> str:
        """``derive_static_deposit_salt`` in backend/app/payments/static_deposit_addresses/service.py, written out again
        so the scenario checks it."""
        message = STATIC_DEPOSIT_SALT_DOMAIN
        for field in (str(account_id), chain_key, customer_reference):
            encoded = field.encode("utf-8")
            message += len(encoded).to_bytes(2, "big") + encoded
        return hmac.digest(bytes.fromhex(seed_hex), message, "sha256").hex()

    def check_address_id(self, static_deposit_address_id: str) -> str:
        """The id as SQL may hold it: only a well-formed ``sda_`` id goes into a statement."""
        if STATIC_DEPOSIT_ADDRESS_ID_PATTERN.fullmatch(static_deposit_address_id) is None:
            raise AssertionError(f"not a static deposit address id: {static_deposit_address_id!r}")
        return static_deposit_address_id

    async def wait_for_usdc_balance(self, address: str, *, base_units: int, description: str) -> None:
        chain = self.stack.chain
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while await chain.read_usdc_balance(address) != base_units:
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"{description}: {await chain.read_usdc_balance(address)} USDC base units, expected {base_units}"
                )
            await asyncio.sleep(2)

    async def count_events(self, static_deposit_address_id: str, *, event_type: str) -> int:
        checked_id = self.check_address_id(static_deposit_address_id)
        return int(
            await self.database.run_sql(
                "SELECT count(*) FROM account_events WHERE invoice_id IS NULL "  # noqa: S608
                f"AND event_type = '{event_type}' "
                f"AND data->'deposit_address'->>'id' = '{checked_id}'"
            )
        )

    async def wait_for_events(self, static_deposit_address_id: str, *, event_type: str, count: int) -> None:
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        while await self.count_events(static_deposit_address_id, event_type=event_type) < count:
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"{static_deposit_address_id}: not {count} {event_type} in {SCENARIO_TIMEOUT_SECONDS} s"
                )
            await asyncio.sleep(2)

    async def check_payment_webhook(
        self, static_deposit_address_id: str, *, webhook_secret: str, payment_hash: str
    ) -> None:
        """``deposit_address.payment_received`` signed at the receiver. Only this address's records count: an earlier
        scenario's retried delivery can land on this receiver too."""

        def select_this_address_payment_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
            return [
                record
                for record in self.stack.webhook_receiver.select_records(
                    records, event_type="deposit_address.payment_received"
                )
                if self.documents.read_value(
                    self.stack.webhook_receiver.read_body(record), "data", "deposit_address", "id"
                )
                == static_deposit_address_id
            ]

        records = await self.stack.webhook_receiver.wait_for_records(
            description="deposit_address.payment_received delivered",
            condition=lambda records: (
                [record["answered_status"] for record in select_this_address_payment_records(records)] == [204]
            ),
        )
        received_record = select_this_address_payment_records(records)[0]
        self.stack.webhook_receiver.check_signatures([received_record], webhook_secret=webhook_secret)
        webhook_data = self.documents.read_object(self.stack.webhook_receiver.read_body(received_record), "data")
        payment = self.documents.read_object(webhook_data, "payment")
        self.checks.require(
            self.documents.read_value(webhook_data, "deposit_address", "id") == static_deposit_address_id
            and payment["value_usd"] == "5.00"
            and str(payment["transaction_hash"]).lower() == payment_hash.lower(),
            message=f"deposit_address.payment_received data: {webhook_data}",
        )

    async def check_token_events(self, static_deposit_address_id: str, *, bearer_headers: dict[str, str]) -> None:
        """The payment's event is in the token's ``GET /events`` too."""
        events_reply = await self.stack.http_client.get(
            f"{self.stack.api.url}/events", params={"limit": 200}, headers=bearer_headers
        )
        self.checks.require(
            events_reply.status_code == 200,
            message=f"token events: {events_reply.status_code} {events_reply.text[:200]}",
        )
        static_events = [
            event
            for event in events_reply.json()["items"]
            if event["invoice_id"] is None and str(event["type"]).startswith("deposit_address.")
        ]
        self.checks.require(
            any(
                event["type"] == "deposit_address.payment_received"
                and event["data"]["deposit_address"]["id"] == static_deposit_address_id
                for event in static_events
            ),
            message=f"token events: {[event['type'] for event in static_events]}",
        )

    async def move_to_cold_tier(self, static_deposit_address_id: str) -> None:
        """Made and last paid over a day ago: only the cold pass reads it now."""
        checked_id = self.check_address_id(static_deposit_address_id)
        age_seconds = int(COLD_TIER_AGE.total_seconds())
        await self.database.run_sql(
            f"UPDATE static_deposit_addresses SET created_at = now() - interval '{age_seconds} seconds', "  # noqa: S608
            f"last_received_at = now() - interval '{age_seconds} seconds' WHERE id = '{checked_id}'"
        )

    async def read_last_received_at(self, static_deposit_address_id: str) -> datetime:
        checked_id = self.check_address_id(static_deposit_address_id)
        epoch_text = await self.database.run_sql(
            "SELECT extract(epoch FROM last_received_at) FROM static_deposit_addresses "  # noqa: S608
            f"WHERE id = '{checked_id}'"
        )
        return datetime.fromtimestamp(float(epoch_text), tz=UTC)
