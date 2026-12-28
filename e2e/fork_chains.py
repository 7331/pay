"""The forked networks of an e2e stack: which ones it runs, the keys it signs with there and how a scenario reads and
sends on one."""

import asyncio
from decimal import Decimal
import math
import secrets
import time
import tomllib

from command_runner import REPOSITORY_ROOT
from eth_abi import encode
from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_typing import HexStr
from eth_utils import keccak
import httpx
from json_documents import JSONDocuments
from pydantic import BaseModel, ConfigDict
from pydantic_settings import BaseSettings, SettingsConfigDict

# PUSH1 0 PUSH1 0 REVERT: every call to an address with this code reverts.
ALWAYS_REVERTING_CODE = "0x60006000fd"
# anvil's public dev keys (mnemonic "test test ... junk"); #0 is the operator, #1 deploys the factory.
DEV_PRIVATE_KEYS = [
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
    "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
]
DEV_ADDRESSES = [Account.from_key(private_key).address for private_key in DEV_PRIVATE_KEYS]


class ForkStackSettings(BaseSettings):
    """``PAY_E2E_...``. The stack name and the ports let parallel runs each have their own stack; the
    defaults are the one stack a person runs."""

    model_config = SettingsConfigDict(env_prefix="PAY_E2E_")

    stack_name: str = "e2e"
    api_port: int = 18081
    anvil_port: int = 18546
    # The mixed stack's second anvil.
    anvil_arbitrum_port: int = 18547
    # ForkChains raises on anything but these: polygon; arbitrum, the same scenarios with ETH where they say POL (whole
    # coins, so "2 POL" is "2 ETH"); mixed, both forks at once with live prices, for checks that need two networks.
    fork_chain: str = "polygon"
    # What the Polygon anvil forks: drpc serves Polygon's archive state on its free tier (publicnode is pruned).
    # run_all_flows.py sets these four, so its stacks share one cache of one block.
    polygon_fork_url: str = "https://polygon.drpc.org"
    # Left out: a few blocks behind the head.
    polygon_fork_block_number: int | None = None
    # The Docker network of the cache, which the Polygon anvil then joins.
    fork_state_network: str = ""
    # What the stack's throwaway keys follow from (StackAccounts).
    account_seed: str = ""
    # "1": the docs' example responses are written over the committed file instead of compared with it.
    write_docs_responses: str = ""


class ForkChain(BaseModel):
    """One forked network of the stack: its chains.toml key and facts, its anvil, and the token and feed the scenarios
    use."""

    model_config = ConfigDict(frozen=True)

    name: str
    chain_key: str
    # The environment variable suffix of the key (``PAY_RPC_URLS_<SUFFIX>``).
    environment_suffix: str
    # chains.toml `name`: what the payer's page shows for the network.
    display_name: str
    chain_id: int
    native_symbol: str
    # The native coin's Chainlink USD feed, which the feed-outage scenario overwrites with code that reverts.
    native_usd_feed_address: str
    usdc_address: str
    # A holder of a lot of USDC: anvil_dealERC20 finds no balance slot in USDC, so it is impersonated and pays.
    usdc_holder_address: str
    anvil_url: str
    # The compose service and the host port of its anvil; the in-network RPC the watcher reads.
    anvil_service: str
    anvil_port: int
    anvil_container_url: str
    # Polygon: ForkStackSettings.polygon_fork_url. Arbitrum's own
    # endpoint keeps the state of about the last 80 minutes (4,000 blocks back answered, 20,000 did not),
    # which is the longest a run on the Arbitrum fork can last (the fork reads remote state lazily, at its fork block).
    fork_url: str
    # The block to fork; none: this far behind the head (StackEnvironmentFile.read_fork_block_number).
    fork_block_number: int | None
    fork_block_distance: int
    # Public endpoints for live prices (the mixed stack, ``PAY_PRICE_RPC_URLS_*``).
    live_price_rpc_urls: tuple[str, ...]
    # The blocks a native rise stays unattributed after: the watcher reads this long (chains.toml,
    # `NATIVE_ATTRIBUTION_MAXIMUM_SECONDS` 400 over the fork's `seconds_per_block`) of blocks back, so a scenario that
    # mines past it mines this many and a bit more.
    native_attribution_window_blocks: int
    # chains.toml, both forks: how often the watcher looks for alerts and after the operator keys.
    operator_check_interval_seconds: int = 10
    native_unit_wei: int = 10**18
    usdc_base_units: int = 10**6


class ForkChains:
    """Which networks ``PAY_E2E_FORK_CHAIN`` puts on the stack. ``primary`` is the one the scenarios run on (in a mixed
    stack Polygon), ``second`` the one a mixed stack adds, ``enabled`` both in the order the payer's `/` offers them."""

    def __init__(self, settings: ForkStackSettings) -> None:
        if settings.fork_chain not in {"polygon", "arbitrum", "mixed"}:
            raise SystemExit(f"PAY_E2E_FORK_CHAIN is polygon, arbitrum or mixed, not {settings.fork_chain!r}")
        self.selection = settings.fork_chain
        # chains.toml's tables by chain key.
        self.tables = tomllib.loads((REPOSITORY_ROOT / "backend/chains.toml").read_text())["chains"]
        # Aave v3 aPolUSDCn holds about 11M native USDC; aArbUSDCn about 37M.
        self.polygon = self.build_chain(
            name="polygon", chain_key="local_fork", environment_suffix="LOCAL_FORK",
            usdc_holder_address="0xA4D94019934D8333Ef880ABFFbF2FDd611C762BD", anvil_service="anvil",
            anvil_port=settings.anvil_port, fork_url=settings.polygon_fork_url,
            fork_block_number=settings.polygon_fork_block_number, fork_block_distance=20,
            live_price_rpc_urls=("https://polygon-bor-rpc.publicnode.com", "https://polygon.drpc.org"),
        )  # fmt: skip
        is_mixed = self.selection == "mixed"
        self.arbitrum = self.build_chain(
            name="arbitrum", chain_key="local_arbitrum_fork", environment_suffix="LOCAL_ARBITRUM_FORK",
            usdc_holder_address="0x724dc807b04555b71ed48a6896b6F41593b8C637",
            anvil_service="anvil-arbitrum" if is_mixed else "anvil",
            anvil_port=settings.anvil_arbitrum_port if is_mixed else settings.anvil_port,
            fork_url="https://arb1.arbitrum.io/rpc", fork_block_number=None, fork_block_distance=80,
            live_price_rpc_urls=("https://arb1.arbitrum.io/rpc", "https://arbitrum-one-rpc.publicnode.com"),
        )  # fmt: skip
        self.primary = self.arbitrum if self.selection == "arbitrum" else self.polygon
        self.second = self.arbitrum if is_mixed else None
        self.enabled = [self.primary] if self.second is None else [self.primary, self.second]

    def build_chain(
        self, *, name: str, chain_key: str, environment_suffix: str, usdc_holder_address: str, anvil_service: str,
        anvil_port: int, fork_url: str, fork_block_number: int | None, fork_block_distance: int,
        live_price_rpc_urls: tuple[str, ...],
    ) -> ForkChain:  # fmt: skip
        table = self.tables[chain_key]
        native_asset = next(asset for asset in table["assets"] if not asset["token_address"])
        usdc_asset = next(asset for asset in table["assets"] if asset["symbol"] == "USDC")
        return ForkChain(
            name=name, chain_key=chain_key, environment_suffix=environment_suffix, display_name=table["name"],
            chain_id=table["chain_id"], native_symbol=native_asset["symbol"],
            native_usd_feed_address=native_asset["usd_feed"], usdc_address=usdc_asset["token_address"],
            usdc_holder_address=usdc_holder_address, anvil_url=f"http://127.0.0.1:{anvil_port}",
            anvil_service=anvil_service, anvil_port=anvil_port, anvil_container_url=f"http://{anvil_service}:8545",
            fork_url=fork_url, fork_block_number=fork_block_number, fork_block_distance=fork_block_distance,
            live_price_rpc_urls=live_price_rpc_urls,
            native_attribution_window_blocks=math.ceil(400 / float(table["seconds_per_block"])),
        )  # fmt: skip


class StackAccounts:
    """Payers and third parties are fresh keys signed for locally: on a Polygon fork the dev accounts are locked ("No
    Signer available") and carry EIP-7702 delegations sweeper bots set on mainnet. Each made before the stack starts
    gets the native coin of every fork when it does (ForkStack.warm_fork_state). The keys follow from ``seed`` in the
    order they are made, so parallel stacks sharing the run's seed ask the forked endpoint for the same addresses only
    once."""

    def __init__(self, seed: str) -> None:
        self.seed = seed or secrets.token_hex(32)
        self.by_address: dict[str, LocalAccount] = {}
        # The sweeper pool (PAY_SWEEPER_PRIVATE_KEYS_LOCAL_FORK): fresh keys, so a scenario can also sign
        # with one directly (a key used elsewhere).
        self.sweepers = [self.create() for _ in range(3)]
        # The treasury Safe's owner, whose key reaches the CLI by its variable's name only
        # (``treasury execute-setup --owner-key-environment-variable``).
        self.treasury_owner = self.create()
        self.treasury_owner_key_setting = "PAY_E2E_TREASURY_OWNER_PRIVATE_KEY"

    def create(self) -> LocalAccount:
        account = Account.from_key(keccak(text=f"{self.seed}:{len(self.by_address)}"))
        self.add(account)
        return account

    def add(self, *accounts: LocalAccount) -> None:
        self.by_address.update({account.address: account for account in accounts})

    def format_private_key(self, account: LocalAccount) -> str:
        return "0x" + account.key.hex().removeprefix("0x")


class ForkChainClient:
    """Reads and sends on one fork of the stack. ``network`` holds the fork's facts (its keys, addresses and units)."""

    def __init__(self, network: ForkChain, *, http_client: httpx.AsyncClient, accounts: StackAccounts) -> None:
        self.network = network
        self.http_client = http_client
        self.accounts = accounts
        self.documents = JSONDocuments()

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
        """A local account's signed transaction at its pending nonce, as 0x hex (sent, or replayed by
        ``anvil_reorg``)."""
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

    async def pay_native(self, to: str, *, sender: str, value_wei: int) -> str:
        """Mined; the transaction's hash."""
        transaction_hash = await self.send_transaction(sender=sender, to=to, value_wei=value_wei)
        await self.wait_for_receipt(transaction_hash)
        return transaction_hash

    async def pay_usdc(self, to: str, *, sender: str, base_units: int) -> str:
        """Mined; the transaction's hash. The sender holds the USDC."""
        transaction_hash = await self.send_transaction(
            sender=sender,
            to=self.network.usdc_address,
            data=self.build_erc20_transfer_data(to, base_units=base_units),
        )
        await self.wait_for_receipt(transaction_hash)
        return transaction_hash

    async def wait_for_receipt(self, transaction_hash: str) -> dict[str, str]:
        """The receipt of a transaction that succeeded."""
        if (receipt := await self.wait_for_any_receipt(transaction_hash))["status"] != "0x1":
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
