"""Polygon mainnet through free public endpoints, as the live run's payers use it."""

import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal
import time

from eth_abi import encode
from eth_account.signers.local import LocalAccount
from eth_typing import HexStr
from eth_utils import function_signature_to_4byte_selector
from flow_checks import FlowChecks
import httpx

RPC_URLS = [
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://tenderly.rpc.polygon.community",
]
CHAIN_ID = 137
GWEI = 10**9
WEI_PER_POL = 10**18
NATIVE_TRANSFER_GAS = 21_000
# Polygon's pools refuse a tip under 25 gwei (https://docs.polygon.technology/tools/gas/polygon-gas-station.md).
MINIMUM_TIP = 30 * GWEI
POL_USD_FEED = "0xAB594600376Ec9fD91F8e885dADF0CE036862dE0"
# backend/chains.toml; both have 6 decimals.
TOKEN_ADDRESSES = {
    "USDC": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359",
    "USDT": "0xc2132D05D31c914a87C6611C10748AEb04B58e8F",
}
TOKEN_DECIMALS = 6
TRANSFER_SELECTOR = function_signature_to_4byte_selector("transfer(address,uint256)")
BALANCE_OF_SELECTOR = function_signature_to_4byte_selector("balanceOf(address)")


class PolygonLiveChain:
    """Reads and sends. The operator key's own sends go through ``PolygonLiveOperator``, never through the nonces read
    here."""

    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self.http_client = http_client
        self.checks = FlowChecks()
        # The newest nonce each account had mined here: a load-balanced endpoint's lagging node hands back a used nonce.
        self.mined_nonces: dict[str, int] = {}
        # The newest block a receipt this run waited for was mined in; the leftovers' return reads balances there.
        self.newest_receipt_block = 0

    async def call_rpc(self, method: str, *params: object) -> object:
        """The first public endpoint that answers without an error. A load balancer's lagging backend can refuse what
        another serves (publicnode answered a fresh transaction's receipt with "Archive requests require a personal
        token", 2026-10-13), so an error moves to the next endpoint; only every endpoint refusing raises."""
        failures = []
        for rpc_url in RPC_URLS:
            request_body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
            try:
                reply = (await self.http_client.post(rpc_url, json=request_body)).json()
            except (httpx.HTTPError, ValueError) as error:
                failures.append(f"{rpc_url}: {type(error).__name__}")
                continue
            if "error" in reply:
                failures.append(f"{rpc_url}: {reply['error']}")
                continue
            return reply["result"]
        raise AssertionError(f"{method}: no RPC answered ({failures})")

    async def read_quantity(self, method: str, *params: object) -> int:
        return int(str(await self.call_rpc(method, *params)), 16)

    async def broadcast_to_every_rpc(self, raw_transaction: str) -> dict[str, str]:
        """Send to every endpoint at once, for wide propagation; what each answered."""
        sends = [
            asyncio.create_task(self.send_to_rpc(rpc_url, raw_transaction=raw_transaction)) for rpc_url in RPC_URLS
        ]
        try:
            await asyncio.wait(sends)
        except asyncio.CancelledError:
            # Ctrl-C: the sends are on their way, so they are let finish. What cleans up after them (a filled operator
            # nonce, the leftovers' return) must not start while one may still go out.
            await asyncio.wait(sends)
            raise
        return dict(zip(RPC_URLS, [send.result() for send in sends], strict=True))

    async def send_to_rpc(self, rpc_url: str, *, raw_transaction: str) -> str:
        request_body = {"jsonrpc": "2.0", "id": 1, "method": "eth_sendRawTransaction", "params": [raw_transaction]}
        try:
            reply = (await self.http_client.post(rpc_url, json=request_body)).json()
        except (httpx.HTTPError, ValueError) as error:
            return f"error {type(error).__name__}"
        if "error" not in reply:
            return "accepted"
        # Some endpoints answer the error as a bare string, not {code, message}.
        match reply["error"]:
            case dict() as error:
                return f"error {error.get('message')}"
            case error:
                return f"error {error}"

    async def read_native_balance(self, address: str, *, block_tag: str = "latest") -> int:
        return await self.read_quantity("eth_getBalance", address, block_tag)

    async def read_pending_nonce(self, address: str) -> int:
        return await self.read_quantity("eth_getTransactionCount", address, "pending")

    async def read_next_nonce(self, address: str) -> int:
        return max(await self.read_pending_nonce(address), self.mined_nonces.get(address, -1) + 1)

    async def read_receipt(self, transaction_hash: str) -> dict[str, str] | None:
        match await self.call_rpc("eth_getTransactionReceipt", transaction_hash):
            case dict() as receipt:
                return receipt
            case _:
                return None

    async def wait_for_receipt(self, transaction_hash: str, *, timeout_seconds: float = 180) -> dict[str, str]:
        deadline = time.monotonic() + timeout_seconds
        while (receipt := await self.read_receipt(transaction_hash)) is None:
            self.checks.require(
                time.monotonic() < deadline, message=f"{transaction_hash} not mined in {timeout_seconds} s"
            )
            await asyncio.sleep(2)
        self.newest_receipt_block = max(self.newest_receipt_block, int(receipt["blockNumber"], 16))
        self.checks.require(receipt["status"] == "0x1", message=f"{transaction_hash} reverted")
        return receipt

    async def read_fees(self) -> tuple[int, int, int]:
        """(base fee, max fee, tip) the way the watcher picks them."""
        match await self.call_rpc("eth_getBlockByNumber", "latest", False):
            case dict() as latest_block:
                base_fee = int(latest_block["baseFeePerGas"], 16)
            case _:
                base_fee = 0
        tip = max(await self.read_quantity("eth_maxPriorityFeePerGas"), MINIMUM_TIP)
        return base_fee, 2 * base_fee + tip, tip

    def sign_transaction(
        self,
        account: LocalAccount,
        *,
        nonce: int,
        to: str,
        value_wei: int,
        maximum_fee: int,
        tip: int,
        gas: int,
        call_data: bytes = b"",
    ) -> tuple[str, str]:
        """(the raw transaction, its hash)."""
        signed = account.sign_transaction({
            "type": 2, "chainId": CHAIN_ID, "nonce": nonce, "to": HexStr(to), "value": value_wei,
            "data": call_data, "gas": gas, "maxPriorityFeePerGas": tip, "maxFeePerGas": maximum_fee,
        })  # fmt: skip
        return "0x" + signed.raw_transaction.hex().removeprefix("0x"), "0x" + signed.hash.hex().removeprefix("0x")

    async def estimate_transfer_gas(self, account: LocalAccount, *, to: str, value_wei: int) -> int:
        """21,000 for an account; more for a deposit that already holds the forwarder clone (it runs code)."""
        estimate = await self.read_quantity(
            "eth_estimateGas", {"from": account.address, "to": to, "value": hex(value_wei)}
        )
        return NATIVE_TRANSFER_GAS if estimate <= NATIVE_TRANSFER_GAS else estimate * 5 // 4

    async def estimate_call_gas(self, account: LocalAccount, *, to: str, value_wei: int, call_data: bytes) -> int:
        estimate_request = {"from": account.address, "to": to, "value": hex(value_wei), "data": "0x" + call_data.hex()}
        return await self.read_quantity("eth_estimateGas", estimate_request) * 5 // 4

    async def send_native(self, account: LocalAccount, *, to: str, value_wei: int, nonce: int | None = None) -> str:
        """Send with the fees a wallet would pick and wait until mined."""
        _, maximum_fee, tip = await self.read_fees()
        gas = await self.estimate_transfer_gas(account, to=to, value_wei=value_wei)
        nonce = await self.read_next_nonce(account.address) if nonce is None else nonce
        raw_transaction, transaction_hash = self.sign_transaction(
            account, nonce=nonce, to=to, value_wei=value_wei, maximum_fee=maximum_fee, tip=tip, gas=gas
        )
        await self.broadcast_to_every_rpc(raw_transaction)
        await self.wait_for_receipt(transaction_hash)
        self.mined_nonces[account.address] = nonce
        return transaction_hash

    async def send_contract_call(self, account: LocalAccount, *, to: str, value_wei: int, call_data: bytes) -> str:
        _, maximum_fee, tip = await self.read_fees()
        gas = await self.estimate_call_gas(account, to=to, value_wei=value_wei, call_data=call_data)
        nonce = await self.read_next_nonce(account.address)
        raw_transaction, transaction_hash = self.sign_transaction(
            account, nonce=nonce, to=to, value_wei=value_wei, maximum_fee=maximum_fee, tip=tip, gas=gas,
            call_data=call_data,
        )  # fmt: skip
        await self.broadcast_to_every_rpc(raw_transaction)
        await self.wait_for_receipt(transaction_hash)
        self.mined_nonces[account.address] = nonce
        return transaction_hash

    async def read_token_balance(self, address: str, *, symbol: str, block_tag: str = "latest") -> int:
        call_data = "0x" + (BALANCE_OF_SELECTOR + encode(["address"], [address])).hex()
        return await self.read_quantity("eth_call", {"to": TOKEN_ADDRESSES[symbol], "data": call_data}, block_tag)

    async def send_token(self, account: LocalAccount, *, symbol: str, to: str, base_units: int) -> str:
        return await self.send_contract_call(
            account, to=TOKEN_ADDRESSES[symbol], value_wei=0, call_data=self.build_token_transfer(to, base_units=base_units)
        )  # fmt: skip

    def build_token_transfer(self, recipient: str, *, base_units: int) -> bytes:
        return TRANSFER_SELECTOR + encode(["address", "uint256"], [recipient, base_units])

    async def wait_for_balance_change(
        self, read_balance: Callable[[], Awaitable[int]], *, before: int, expected_change: int
    ) -> int:
        """The change once it shows: a lagging node can still answer the balance from before the block."""
        deadline = time.monotonic() + 90
        while (change := await read_balance() - before) != expected_change and time.monotonic() < deadline:
            await asyncio.sleep(3)
        return change

    async def read_pol_price_usd(self) -> Decimal:
        """Chainlink's POL/USD feed on Polygon (chains.toml), ``latestRoundData`` answer with 8 decimals."""
        reply = str(await self.call_rpc("eth_call", {"to": POL_USD_FEED, "data": "0xfeaf968c"}, "latest"))
        return Decimal(int(reply[2 + 64 : 2 + 128], 16)).scaleb(-8)

    def to_wei(self, amount_text: str) -> int:
        return int(Decimal(amount_text).scaleb(18))

    def to_token_units(self, amount_text: str) -> int:
        return int(Decimal(amount_text).scaleb(TOKEN_DECIMALS))
