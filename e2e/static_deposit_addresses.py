"""Customers' static deposit addresses (PLAN.md section 17) through the API, for the scenario that checks them and for
the docs' example requests."""

import asyncio
from collections.abc import Callable
import time

from fork_stack import ForkStack
from gateway_api import SCENARIO_TIMEOUT_SECONDS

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
            static_deposit_address = reply.json()
            if condition(static_deposit_address):
                return static_deposit_address
            if time.monotonic() > deadline:
                self.stack.log.write("timeout", waiting_for=description, static_deposit_address=static_deposit_address)
                raise AssertionError(f"{static_deposit_address_id}: no {description} in {SCENARIO_TIMEOUT_SECONDS} s")
            await asyncio.sleep(2)

    async def pay_usdc(self, deposit_address: str, *, payer: str, base_units: int) -> str:
        """Mined; the transaction's hash. The payer holds the USDC."""
        chain = self.stack.chain
        transaction_hash = await chain.send_transaction(
            sender=payer,
            to=chain.network.usdc_address,
            data=chain.build_erc20_transfer_data(deposit_address, base_units=base_units),
        )
        await chain.wait_for_receipt(transaction_hash)
        return transaction_hash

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
        await self.pay_usdc(
            str(static_deposit_address["address"]), payer=payer_address, base_units=5 * network.usdc_base_units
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
