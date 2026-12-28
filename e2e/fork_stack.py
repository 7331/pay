"""The e2e stack on an anvil fork of Polygon mainnet (PLAN.md section 12), shared by every flow that needs no live
network: `ForkStack` starts it, runs a flow's scenarios on it and removes it.

`PAY_E2E_FORK_CHAIN` picks the fork (2026-10-14, PLAN.md section 15): `polygon` (the default, chain key `local_fork`),
`arbitrum` (an anvil fork of Arbitrum One, chain key `local_arbitrum_fork`; the same scenarios, with ETH where they say
POL, whole coins, so "2 POL" is "2 ETH") or `mixed`: the Polygon fork as above plus a second anvil, `anvil-arbitrum`
(compose profile `local-arbitrum-chain`), an Arbitrum One fork of its own VM on its own port, both chains enabled and
both read live prices over public endpoints (`PAY_PRICE_RPC_URLS_*`), so the two networks' feeds are real and move.
Mixed is for checks that need both networks (the payer picks the network, quantity link slot races); its scenarios are
the caller's: `ForkStack.clients` holds one `ForkChainClient` per network by chain key, `ForkStack.chain` is the primary
one's.

`ForkStack.run_scenarios` brings up its own Compose project (pay-7331-e2e, image tag pay-7331-backend:e2e, both renamed
by `PAY_E2E_STACK_NAME`) with the `local-chain` profile: anvil forks Polygon from drpc (`--block-time 1
--slots-in-an-epoch 1`, so `finalized` trails `latest` by 2 blocks), the factory is deployed with the contracts' forge
script, then migrate, api and watcher start against it. It signs up an account on `/` in Chromium with a virtual
authenticator (e2e/account_passkey_session.py) whose payout address is the stack's operator destination
(`PAY_DEFAULT_DESTINATION_ADDRESS`, the only receiver the float refunds for) and which is the stack's operator account
(`PAY_OPERATOR_ACCOUNT_IDS`: the first account signed up, so id 1, checked after the sign-up; operator alerts go to it
and only its invoices get float refunds), runs each scenario (one failing does not skip the rest), writes the log and
results to the scratch folder and removes the stack unless asked to keep it. Invoice and refund events are read from the
`account_events` table. The operator is anvil's dev account #0; payers are fresh local keys (`StackAccounts.create`);
nothing is sent to a real network.
"""

from pathlib import Path
import re
import secrets

from account_passkey_session import AccountPasskeySession
from account_settings_page import AccountSettingsPage
from command_runner import CommandRunner
from eth_abi import encode
from flow_checks import FlowChecks
from flow_command import Scenarios
from flow_log import FlowLog
from fork_chain_client import ForkChainClient
from fork_chains import ForkChains
from fork_stack_settings import ForkStackSettings
from gateway_api import GatewayApi
from gateway_database import GatewayDatabase
import httpx
from json_documents import JsonDocuments
from playwright.async_api import Browser, async_playwright
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel
from stack_accounts import DEV_ADDRESSES, DEV_PRIVATE_KEYS, StackAccounts
from stack_addresses import StackAddresses
from stack_compose import StackCompose
from stack_environment_file import OPERATOR_ACCOUNT_ID, StackEnvironmentFile
from webhook_receiver_container import WebhookReceiverContainer

FORGE_BINARY = Path.home() / ".foundry/bin/forge"


class MerchantAccount(BaseModel):
    """An account a scenario signed up for itself, with its own API token and webhook."""

    api_token: str
    webhook_secret: str
    session_token: str
    # What its server and its browser send on account routes.
    bearer_headers: dict[str, str]
    session_headers: dict[str, str]


class ForkStack:
    """One run's stack and everything a scenario reaches it by. Made before it starts, so scenarios can take their
    payers from ``accounts`` and get them funded; ``run_scenarios`` starts it, and only then do the addresses and the
    account's session below hold anything."""

    def __init__(self, scratch_folder: Path, *, keep_stack: bool) -> None:
        self.scratch_folder = scratch_folder
        self.keep_stack = keep_stack
        self.settings = ForkStackSettings()
        self.addresses = StackAddresses(self.settings)
        self.chains = ForkChains(self.settings)
        self.accounts = StackAccounts(self.settings.account_seed)
        self.checks = FlowChecks()
        self.log = FlowLog(scratch_folder)
        self.http_client = httpx.AsyncClient(timeout=120)
        self.runner = CommandRunner(scratch_folder / "commands.log")
        self.environment = StackEnvironmentFile(
            scratch_folder / "e2e.env",
            settings=self.settings,
            chains=self.chains,
            accounts=self.accounts,
            http_client=self.http_client,
        )
        self.compose = StackCompose(
            self.addresses.compose_project,
            environment_path=self.environment.path,
            has_second_chain=self.chains.second is not None,
            uses_fork_state_cache=self.settings.fork_state_network != "",
            runner=self.runner,
            log=self.log,
        )
        # One per forked network, by chain key; ``chain`` is the one the scenarios run on.
        self.clients = {
            network.chain_key: ForkChainClient(network, http_client=self.http_client, accounts=self.accounts)
            for network in self.chains.enabled
        }
        self.chain = self.clients[self.chains.primary.chain_key]
        self.api = GatewayApi(
            self.addresses.api_url,
            chain_key=self.chains.primary.chain_key,
            http_client=self.http_client,
            log=self.log,
        )
        self.database = GatewayDatabase(self.compose, api=self.api)
        self.passkey_session = AccountPasskeySession(self.addresses.public_base_url)
        self.webhook_receiver = WebhookReceiverContainer(self.addresses, runner=self.runner, log=self.log)
        # The factory on each fork, by chain key.
        self.factory_addresses: dict[str, str] = {}
        # PAY_DEFAULT_DESTINATION_ADDRESS, the account's payout address: refunds happen only on the account's own
        # invoices paying it (the account is the stack's PAY_OPERATOR_ACCOUNT_IDS).
        self.operator_destination_address = ""
        # The session cookie's value, for a browser context that should be signed in as the account.
        self.account_session_token = ""

    async def run_scenarios(self, scenarios: Scenarios, *, browser: Browser | None = None) -> int:
        """Start the stack, run each named scenario, stop the stack; return the process exit code. ``browser`` signs up
        the account when given, else a throwaway one."""
        self.prepare_scratch_folder()
        results: dict[str, dict[str, object]] = {}
        try:
            await self.start(browser)
            for scenario_name, scenario in scenarios.items():
                try:
                    await self.compose.forget_rate_limit_budgets()
                    results[scenario_name] = {"passed": True, **await scenario()}
                # Broad on purpose: one scenario's crash (an HTTP error, a KeyError) must not skip the rest.
                except Exception as error:  # noqa: BLE001
                    results[scenario_name] = {"passed": False, "error": self.describe_failure(error)}
                    self.log.write(scenario_name, **results[scenario_name])
                    continue
                self.log.write(scenario_name, passed=True)
        except AssertionError as error:
            results["stack"] = {"passed": False, "error": str(error)}
        finally:
            results_text = JsonDocuments().format_indented(results)
            self.write_results(results_text)
            if not self.keep_stack:
                await self.stop()
            await self.http_client.aclose()
        print(results_text)  # noqa: T201
        return 0 if all(result["passed"] for result in results.values()) else 1

    def describe_failure(self, error: Exception) -> str:
        """The failure's message; for steps that ran at once (a task group), each failed one's."""
        match error:
            case ExceptionGroup(exceptions=failures):
                return "; ".join(self.describe_failure(failure) for failure in failures)
        return str(error)

    def prepare_scratch_folder(self) -> None:
        self.scratch_folder.mkdir(parents=True, exist_ok=True)
        self.environment.path.unlink(missing_ok=True)

    def write_results(self, results_text: str) -> None:
        (self.scratch_folder / "e2e_results.json").write_text(results_text)

    async def start(self, browser: Browser | None) -> None:
        """Start the anvil(s), deploy the factory on each with forge script, then the rest; sign up the account."""
        await self.environment.create()
        await self.compose.run("build")
        await self.compose.run("up", "-d", "--wait", *self.list_anvil_services())
        for network in self.chains.enabled:
            self.factory_addresses[network.chain_key] = await self.deploy_factory(self.clients[network.chain_key])
        for network in self.chains.enabled:
            self.environment.write_setting(
                f"PAY_FACTORY_ADDRESS_{network.environment_suffix}", value=self.factory_addresses[network.chain_key]
            )
        # Named services only: the anvils (and the factories on them) must not be recreated.
        await self.compose.run("up", "-d", "--wait", "postgres", "redis", "migrate", "api", "watcher")
        for client in self.clients.values():
            await self.warm_fork_state(client)
        self.operator_destination_address = self.environment.read_setting("PAY_DEFAULT_DESTINATION_ADDRESS")
        self.account_session_token = await self.sign_up_operator_account(browser)
        self.api.account_headers = self.passkey_session.build_request_headers(self.account_session_token)
        await self.check_operator_account_signed_up()
        self.log.write("stack_started", factory_addresses=self.factory_addresses, fork_chain=self.chains.selection)

    def list_anvil_services(self) -> list[str]:
        return [network.anvil_service for network in self.chains.enabled]

    async def deploy_factory(self, client: ForkChainClient) -> str:
        """The factory on the fork's anvil, with the contracts' forge script and dev key #1; its address."""
        network = client.network
        # Build output goes to the scratch folder, not contracts/.
        forge_environment = {"FOUNDRY_OUT": str(self.scratch_folder / "forge-out"),
                             "FOUNDRY_CACHE_PATH": str(self.scratch_folder / "forge-cache"),
                             "FOUNDRY_BROADCAST": str(self.scratch_folder / f"forge-broadcast-{network.name}")}  # fmt: skip
        deploy_output = await self.runner.run(
            [str(FORGE_BINARY), "script", "--root", "contracts",
             "contracts/script/DeployDepositForwarderFactory.s.sol:DeployDepositForwarderFactory",
             "--rpc-url", network.anvil_url, "--broadcast", "--private-key", DEV_PRIVATE_KEYS[1]],
            added_environment=forge_environment,
        )  # fmt: skip
        factory_match = re.search(r"DepositForwarderFactory: (0x[0-9a-fA-F]{40})", deploy_output)
        if factory_match is None:
            raise AssertionError(f"forge script printed no factory address on {network.chain_key}")
        return factory_match.group(1)

    async def warm_fork_state(self, client: ForkChainClient) -> None:
        """Read every Chainlink feed, Multicall3 and the tokens once through the anvil: a fork fetches remote state
        lazily and the first feed read took 34 s (2026-10-09), past the API's RPC timeout. Then fund the operator and
        every local account with the native coin and give the USDC holder gas."""
        network = client.network
        table = self.chains.tables[network.chain_key]
        feed_addresses = [table["eur_usd_feed"], *(asset["usd_feed"] for asset in table["assets"])]
        if table.get("sequencer_uptime_feed"):
            feed_addresses.append(table["sequencer_uptime_feed"])
        token_addresses = [asset["token_address"] for asset in table["assets"] if asset["token_address"]]
        calls = [(feed, selector) for feed in feed_addresses for selector in ("0xfeaf968c", "0x313ce567")]
        calls += [(token, "0x70a08231" + encode(["address"], [DEV_ADDRESSES[0]]).hex()) for token in token_addresses]
        calls.append(("0xcA11bde05977b3631167028862bE2a173976CA11", "0x42cbb15c"))
        for target, data in calls:
            await client.call("eth_call", {"to": target, "data": data}, "latest")
        # Dev account #0 (the refund key) carries an EIP-7702 delegation on mainnet to a contract that forwards what it
        # receives: a native top-up from the treasury would leave at once. The fork drops it.
        await client.call("anvil_setCode", DEV_ADDRESSES[0], "0x")
        await client.call("anvil_impersonateAccount", network.usdc_holder_address)
        await client.call("anvil_setBalance", network.usdc_holder_address, hex(10 * network.native_unit_wei))
        for funded_address in [DEV_ADDRESSES[0], *self.accounts.by_address]:
            await client.call("anvil_setBalance", funded_address, hex(10_000 * network.native_unit_wei))

    async def sign_up_operator_account(self, browser: Browser | None) -> str:
        """Sign up an account on `/` (payout address: the operator's), in the given browser or a throwaway one; return
        the session cookie's token."""
        username = self.create_username()
        payout_address = self.operator_destination_address
        try:
            if browser is None:
                return await self.passkey_session.sign_up_in_new_browser(
                    username=username, payout_address=payout_address
                )
            browser_context = await browser.new_context()
            try:
                page = await browser_context.new_page()
                await self.passkey_session.add_virtual_authenticator(page)
                return await self.passkey_session.sign_up_on_page(
                    page, username=username, payout_address=payout_address
                )
            finally:
                await browser_context.close()
        except (AssertionError, PlaywrightError) as error:
            raise AssertionError(f"account sign-up failed: {error}") from error

    async def check_operator_account_signed_up(self) -> None:
        """The stack's account must be the one ``PAY_OPERATOR_ACCOUNT_IDS`` names, or no refund or operator alert
        scenario can pass."""
        operator_account_payout_address = await self.database.run_sql(
            f"SELECT payout_address FROM accounts WHERE id = {OPERATOR_ACCOUNT_ID}"  # noqa: S608
        )
        self.checks.require(
            operator_account_payout_address.lower() == self.operator_destination_address.lower(),
            message=f"account {OPERATOR_ACCOUNT_ID} (PAY_OPERATOR_ACCOUNT_IDS) is not the stack's signed-up account",
        )

    def create_username(self) -> str:
        return f"e2e_{secrets.token_hex(4)}"

    async def sign_up_merchant(self, payout_address: str) -> MerchantAccount:
        """A fresh account in a throwaway browser, its API token and its webhook (pointing at the receiver), made on
        /settings."""
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                browser_context = await browser.new_context()
                page = await browser_context.new_page()
                await self.passkey_session.add_virtual_authenticator(page)
                await self.passkey_session.sign_up_on_page(
                    page, username=self.create_username(), payout_address=payout_address
                )
                await page.goto(f"{self.addresses.public_base_url}/settings")
                settings_page = AccountSettingsPage(page)
                api_token = await settings_page.make_api_token()
                await settings_page.close_sheet()
                webhook_secret = await settings_page.set_webhook(self.webhook_receiver.url)
                session_token = await self.passkey_session.read_session_token(browser_context)
                return MerchantAccount(
                    api_token=api_token,
                    webhook_secret=webhook_secret,
                    session_token=session_token,
                    bearer_headers={"Authorization": f"Bearer {api_token}"},
                    session_headers=self.passkey_session.build_request_headers(session_token),
                )
            finally:
                await browser.close()

    async def stop(self) -> None:
        await self.compose.save_service_logs(
            "api", "watcher", *self.list_anvil_services(), output_path=self.scratch_folder / "stack.log"
        )
        await self.compose.run("down", "-v")
