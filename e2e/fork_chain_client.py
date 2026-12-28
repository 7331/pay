"""One forked network, through its anvil."""

import asyncio
from decimal import Decimal
import time

from eth_abi import encode
from eth_typing import HexStr
from fork_chains import ForkChain
import httpx
from json_documents import JsonDocuments
from stack_accounts import StackAccounts


class ForkChainClient:
    """Reads and sends on one fork of the stack. ``network`` holds the fork's facts (its keys, addresses and units)."""

    def __init__(self, network: ForkChain, *, http_client: httpx.AsyncClient, accounts: StackAccounts) -> None:
        self.network = network
        self.http_client = http_client
        self.accounts = accounts
        self.documents = JsonDocuments()

    async def call(self, method: str, *params: object) -> object:
        body = await self.call_raw(method, params=list(params))
        if "error" in body:
            raise AssertionError(f"{method}: {body['error']}")
        return body["result"]

    async def call_raw(self, method: str, *, params: list[object]) -> dict[str, object]:
        """The whole JSON-RPC reply, error included (the injected browser wallet passes errors on to the page)."""
        reply = await self.http_client.post(
            self.network.anvil_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        )
        return reply.json()

    async def send_transaction(
        self, *, sender: str, to: str, value_wei: int = 0, data: str = "0x", gas: int | None = None
    ) -> str:
        """Sign locally for a local account (eth_sendRawTransaction); anyone else must be impersonated."""
        if sender not in self.accounts.by_address:
            transaction: dict[str, str] = {"from": sender, "to": to, "value": hex(value_wei), "data": data}
            if gas is not None:
                transaction["gas"] = hex(gas)
            return str(await self.call("eth_sendTransaction", transaction))
        raw_transaction = await self.sign_local_transaction(
            sender=sender, to=to, value_wei=value_wei, data=data, gas=gas
        )
        return str(await self.call("eth_sendRawTransaction", raw_transaction))

    async def sign_local_transaction(
        self, *, sender: str, to: str, value_wei: int = 0, data: str = "0x", gas: int | None = None
    ) -> str:
        """A local account's signed transaction at its pending nonce, as 0x hex (sent, or replayed by ``anvil_reorg``)."""
        account = self.accounts.by_address[sender]
        nonce = int(str(await self.call("eth_getTransactionCount", sender, "pending")), 16)
        if gas is None:
            estimate = {"from": sender, "to": to, "value": hex(value_wei), "data": data}
            gas = int(str(await self.call("eth_estimateGas", estimate)), 16) * 3 // 2
        latest_block = self.documents.read_object(await self.call("eth_getBlockByNumber", "latest", False))
        base_fee = int(str(latest_block["baseFeePerGas"]), 16)
        tip = 50 * 10**9
        signed = account.sign_transaction({
            "type": 2, "chainId": self.network.chain_id, "nonce": nonce, "to": HexStr(to), "value": value_wei,
            "data": HexStr(data), "gas": gas, "maxPriorityFeePerGas": tip, "maxFeePerGas": 2 * base_fee + tip,
        })  # fmt: skip
        return "0x" + signed.raw_transaction.hex().removeprefix("0x")

    async def wait_for_receipt(self, transaction_hash: str) -> dict[str, str]:
        """The receipt of a transaction that succeeded."""
        receipt = await self.wait_for_any_receipt(transaction_hash)
        if receipt["status"] != "0x1":
            raise AssertionError(f"transaction {transaction_hash} reverted")
        return receipt

    async def wait_for_any_receipt(self, transaction_hash: str) -> dict[str, str]:
        """The mined receipt, a reverted transaction's too."""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            match await self.call("eth_getTransactionReceipt", transaction_hash):
                case dict() as receipt:
                    return receipt
            await asyncio.sleep(0.5)
        raise AssertionError(f"transaction {transaction_hash} was not mined in 30 s")

    async def pause_mining(self) -> None:
        """No blocks until ``resume_mining`` or an explicit ``evm_mine``; sent transactions wait in anvil's pool."""
        await self.call("evm_setIntervalMining", 0)
        await self.call("evm_setAutomine", False)

    async def resume_mining(self) -> None:
        await self.call("evm_setIntervalMining", 1)

    async def read_native_balance(self, address: str) -> int:
        return int(str(await self.call("eth_getBalance", address, "latest")), 16)

    async def read_usdc_balance(self, address: str) -> int:
        call_data = "0x70a08231" + encode(["address"], [address]).hex()
        return int(str(await self.call("eth_call", {"to": self.network.usdc_address, "data": call_data}, "latest")), 16)

    async def fund_with_usdc(self, recipient: str, *, base_units: int) -> None:
        """Move USDC from the impersonated holder (ForkStack.warm_fork_state impersonates it and gives it gas)."""
        transaction_hash = await self.send_transaction(
            sender=self.network.usdc_holder_address,
            to=self.network.usdc_address,
            data=self.build_erc20_transfer_data(recipient, base_units=base_units),
        )
        await self.wait_for_receipt(transaction_hash)

    def build_erc20_transfer_data(self, recipient: str, *, base_units: int) -> str:
        return "0xa9059cbb" + encode(["address", "uint256"], [recipient, base_units]).hex()

    def to_base_units(self, amount_text: str, *, decimals: int) -> int:
        return int(Decimal(amount_text).scaleb(decimals))
