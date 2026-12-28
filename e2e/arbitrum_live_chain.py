"""Arbitrum One through public endpoints, as the live run's payer and operator use it."""

import asyncio
import time

from eth_abi import encode
from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
import httpx

CHAIN_ID = 42161
RPC_URLS = ["https://arb1.arbitrum.io/rpc", "https://arbitrum-one-rpc.publicnode.com", "https://arbitrum.drpc.org"]
TOKEN_ADDRESSES = {
    "USDC": "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
    "USDT": "0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9",
}
TRANSFER_SELECTOR = bytes.fromhex("a9059cbb")
BALANCE_SELECTOR = bytes.fromhex("70a08231")
RECEIPT_TIMEOUT_SECONDS = 120
MAXIMUM_TRANSACTION_FEE_WEI = 10**15


class ArbitrumLiveChain:
    """Reads, and sends a signed transaction until it is mined. The caller picks the nonce: the payer's from the chain
    (``send_from_payer``), the operator's from the gateway's allocator (``ArbitrumLiveOperator``)."""

    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self.http_client = http_client
        self.checks = FlowChecks()

    async def call_rpc(self, method: str, *params: object) -> object:
        for rpc_url in RPC_URLS:
            try:
                response = await self.http_client.post(
                    rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
                )
                response.raise_for_status()
                result = response.json()
                if "result" in result:
                    return result["result"]
            except (httpx.HTTPError, ValueError):
                continue
        raise RuntimeError(f"Arbitrum RPC did not answer {method}")

    async def read_quantity(self, method: str, *params: object) -> int:
        return int(str(await self.call_rpc(method, *params)), 16)

    async def is_expected_chain(self) -> bool:
        return await self.read_quantity("eth_chainId") == CHAIN_ID

    async def read_native_balance(self, address: str) -> int:
        return await self.read_quantity("eth_getBalance", address, "latest")

    async def read_token_balance(self, address: str, *, symbol: str) -> int:
        call_data = "0x" + (BALANCE_SELECTOR + encode(["address"], [address])).hex()
        return await self.read_quantity("eth_call", {"to": TOKEN_ADDRESSES[symbol], "data": call_data}, "latest")

    def build_token_transfer(self, recipient: str, *, base_units: int) -> bytes:
        return TRANSFER_SELECTOR + encode(["address", "uint256"], [recipient, base_units])

    async def wait_for_mined_receipt(self, transaction_hash: str) -> None:
        deadline = time.monotonic() + RECEIPT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            match await self.call_rpc("eth_getTransactionReceipt", transaction_hash):
                case None:
                    await asyncio.sleep(2)
                case dict() as receipt:
                    self.checks.require(
                        int(receipt["status"], 16) == 1, message=f"transaction reverted: {transaction_hash}"
                    )
                    return
                case answer:
                    raise TypeError(f"{transaction_hash}: the endpoint answered {answer!r}, not a receipt")
        raise RuntimeError(f"transaction was not mined within {RECEIPT_TIMEOUT_SECONDS}s: {transaction_hash}")

    async def prepare_transaction(
        self, account: LocalAccount, *, destination: str, amount_wei: int, call_data: bytes = b""
    ) -> dict:
        """Everything but the nonce."""
        latest_block = await self.call_rpc("eth_getBlockByNumber", "latest", False)
        priority_fee = await self.read_quantity("eth_maxPriorityFeePerGas")
        match latest_block:
            case {"baseFeePerGas": base_fee}:
                maximum_fee = 2 * int(str(base_fee), 16) + priority_fee
            case _:
                raise TypeError(f"the endpoint answered {latest_block!r}, not the latest block")
        estimate_fields = {
            "from": account.address,
            "to": destination,
            "value": hex(amount_wei),
            "data": "0x" + call_data.hex(),
        }
        # Nitro's estimate includes the L1 posting component. A fixed 21,000 gas limit is not a native-transfer estimate.
        gas_limit = await self.read_quantity("eth_estimateGas", estimate_fields) * 5 // 4 + 10_000
        self.checks.require(
            gas_limit * maximum_fee <= MAXIMUM_TRANSACTION_FEE_WEI, message="live run fee estimate exceeds its limit"
        )
        return {
            "type": 2,
            "chainId": CHAIN_ID,
            "to": destination,
            "value": amount_wei,
            "data": call_data,
            "gas": gas_limit,
            "maxFeePerGas": maximum_fee,
            "maxPriorityFeePerGas": priority_fee,
        }

    async def broadcast_until_mined(self, account: LocalAccount, *, transaction: dict) -> str:
        signed = account.sign_transaction(transaction)
        expected_hash = "0x" + signed.hash.hex().removeprefix("0x")
        raw_transaction = "0x" + signed.raw_transaction.hex().removeprefix("0x")
        # Rebroadcast the same signed transaction only; an unclear response never allocates a replacement nonce.
        for rpc_url in RPC_URLS:
            try:
                response = await self.http_client.post(
                    rpc_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": "eth_sendRawTransaction", "params": [raw_transaction]},
                )
                if response.json().get("result") == expected_hash:
                    await self.wait_for_mined_receipt(expected_hash)
                    return expected_hash
            except (httpx.HTTPError, ValueError):
                continue
        await self.wait_for_mined_receipt(expected_hash)
        return expected_hash

    async def read_pending_nonce(self, address: str) -> int:
        return await self.read_quantity("eth_getTransactionCount", address, "pending")

    async def send_from_payer(
        self, payer: LocalAccount, *, destination: str, amount_wei: int, call_data: bytes = b""
    ) -> str:
        transaction = await self.prepare_transaction(
            payer, destination=destination, amount_wei=amount_wei, call_data=call_data
        )
        transaction["nonce"] = await self.read_pending_nonce(payer.address)
        return await self.broadcast_until_mined(payer, transaction=transaction)
