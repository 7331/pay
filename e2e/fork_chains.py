"""The forked networks of an e2e stack."""

import math
import tomllib

from command_runner import REPOSITORY_ROOT
from fork_stack_settings import ForkStackSettings
from pydantic import BaseModel, ConfigDict


class ForkChain(BaseModel):
    """One forked network of the stack: its chains.toml key and facts, its anvil, and the token and feed the scenarios use."""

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
    # endpoint keeps the state of about the last 80 minutes (2026-10-14: 4,000 blocks back answered, 20,000 did not),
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
        # Aave v3 aPolUSDCn holds about 11M native USDC (2026-10-09); aArbUSDCn about 37M (2026-10-14).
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
