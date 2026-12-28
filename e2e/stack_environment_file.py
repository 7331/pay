"""The settings file of an e2e stack, which compose reads as its env file."""

from pathlib import Path
import secrets

from eth_account import Account
from fork_chains import ForkChain, ForkChains
from fork_stack_settings import ForkStackSettings
import httpx
from stack_accounts import DEV_PRIVATE_KEYS, StackAccounts
from stack_addresses import StackAddresses

ANVIL_BINARY = Path.home() / ".foundry/versions/foundry-rs/foundry/v1.8.5/anvil"
# PAY_OPERATOR_ACCOUNT_IDS: the stack's own account is the first signed up on a fresh database (an identity column).
OPERATOR_ACCOUNT_ID = 1


class StackEnvironmentFile:
    """``e2e.env`` in the scratch folder, mode 600: it holds the run's fresh secrets."""

    def __init__(
        self,
        path: Path,
        *,
        settings: ForkStackSettings,
        chains: ForkChains,
        accounts: StackAccounts,
        http_client: httpx.AsyncClient,
    ) -> None:
        self.path = path
        self.settings = settings
        self.addresses = StackAddresses(settings)
        self.chains = chains
        self.accounts = accounts
        self.http_client = http_client

    async def create(self) -> None:
        """Every setting of a fresh stack. The factory addresses are empty until the factories are deployed."""
        primary, second = self.chains.primary, self.chains.second
        settings = {
            "POSTGRES_PASSWORD": secrets.token_hex(24),
            "LOG_LEVEL": "INFO",
            "PAY_BACKEND_IMAGE": self.addresses.backend_image,
            "PAY_PUBLIC_BASE_URL": self.addresses.public_base_url,
            "PAY_API_PORT": str(self.settings.api_port),
            "PAY_ENABLED_CHAINS": ",".join(chain.chain_key for chain in self.chains.enabled),
            self.accounts.treasury_owner_key_setting: self.accounts.format_private_key(self.accounts.treasury_owner),
            "PAY_DEFAULT_DESTINATION_ADDRESS": Account.create().address,
            # The account the stack signs up first, on an empty accounts table.
            "PAY_OPERATOR_ACCOUNT_IDS": str(OPERATOR_ACCOUNT_ID),
            "PAY_MINIMUM_REFUND_USD": "1.00",
            # Every scenario creates from 127.0.0.1; the cap of 5 would stop the run.
            "PAY_MAXIMUM_OPEN_INVOICES_PER_IP": "1000",
            "PAY_IP_API_KEY": "",
            "PAY_IP_HASH_SALT": secrets.token_hex(32),
            # A fresh test seed per stack; the recovery scenario derives salts from it as the CLI does.
            "PAY_INVOICE_SALT_SEED": secrets.token_hex(32),
            # The webhook scenario's receiver is a container on the stack's own network: plain http, a private address.
            "PAY_WEBHOOK_ALLOW_PRIVATE_HOSTS": "true",
            # The Discord scenario's stand-in for https://discord.com/api: the same receiver container. Read by the API
            # only because the fork chains are the only enabled ones.
            "PAY_E2E_DISCORD_API_BASE_URL": f"http://{self.addresses.webhook_receiver_container}:8080/api",
            "PAY_ANVIL_BINARY": str(ANVIL_BINARY),
            "PAY_ANVIL_PORT": str(self.settings.anvil_port),
            "PAY_ANVIL_CHAIN_ID": str(primary.chain_id),
            "PAY_ANVIL_FORK_URL": primary.fork_url,
            "PAY_ANVIL_FORK_BLOCK_NUMBER": str(await self.read_fork_block_number(primary)),
        }
        for chain in self.chains.enabled:
            suffix = chain.environment_suffix
            settings[f"PAY_RPC_URLS_{suffix}"] = chain.anvil_container_url
            settings[f"PAY_FACTORY_ADDRESS_{suffix}"] = ""
            settings[f"PAY_OPERATOR_PRIVATE_KEY_{suffix}"] = DEV_PRIVATE_KEYS[0]
            settings[f"PAY_SWEEPER_PRIVATE_KEYS_{suffix}"] = ",".join(
                self.accounts.format_private_key(account) for account in self.accounts.sweepers
            )
            if second is not None:
                # The mixed stack's feeds are the real ones, over public endpoints: the forks' own would stand still.
                settings[f"PAY_PRICE_RPC_URLS_{suffix}"] = ",".join(chain.live_price_rpc_urls)
        if second is not None:
            settings["PAY_ANVIL_ARBITRUM_PORT"] = str(self.settings.anvil_arbitrum_port)
            settings["PAY_ANVIL_ARBITRUM_FORK_URL"] = second.fork_url
            settings["PAY_ANVIL_ARBITRUM_FORK_BLOCK_NUMBER"] = str(await self.read_fork_block_number(second))
        self.write_lines([f"{name}={value}" for name, value in settings.items()])

    async def read_fork_block_number(self, chain: ForkChain) -> int:
        """The block set for the run, else a head a few seconds back: every backend behind the load-balanced RPC serves its header (one did not at the
        head, 2026-10-09: "header for hash not found"): 20 Polygon blocks, 80 Arbitrum blocks (0.25 s each)."""
        if chain.fork_block_number is not None:
            return chain.fork_block_number
        reply = await self.http_client.post(
            chain.fork_url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []}, timeout=10
        )
        return int(reply.json()["result"], 16) - chain.fork_block_distance

    def read_setting(self, name: str) -> str:
        for line in self.path.read_text().splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1]
        raise AssertionError(f"the stack's settings have no {name}")

    def write_setting(self, name: str, *, value: str) -> None:
        """Set or replace one setting. A container sees it once it is made anew."""
        kept_lines = [line for line in self.path.read_text().splitlines() if not line.startswith(f"{name}=")]
        self.write_lines([*kept_lines, f"{name}={value}"])

    def write_lines(self, lines: list[str]) -> None:
        self.path.touch(mode=0o600)
        self.path.write_text("".join(f"{line}\n" for line in lines))
