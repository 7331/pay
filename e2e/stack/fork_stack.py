"""The e2e stack on anvil forks, shared by every flow that needs no live network: `ForkStack` starts it, runs a flow's
scenarios on it and removes it. The operator is anvil's dev account #0, payers are fresh local keys, and nothing is sent
to a real network."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import re
import secrets
import subprocess
import time

from eth_abi import encode
from eth_account import Account
import httpx2
from playwright.async_api import Browser, async_playwright
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel
from stack.account_passkey_session import AccountPasskeySession, AccountSettingsPage
from stack.command_runner import CommandRunner
from stack.configuration import ForkStackSettings
from stack.flow_checks import require, wait_until
from stack.flow_command import FlowLog, Scenarios
from stack.fork_chains import ForkChain, ForkChainClient, ForkChains, StackAccounts
from stack.gateway_api import GatewayAPI
from stack.json_documents import JSONDocuments
from standardwebhooks import Webhook


class StackAddresses:
    """The names and URLs that follow from the stack's name and API port."""

    def __init__(self, settings: ForkStackSettings) -> None:
        self.compose_project = f"pay-7331-{settings.stack_name}"
        # Its own tag: a build here must not replace the image the pay-7331 stack restarts from.
        self.backend_image = f"pay-7331-backend:{settings.stack_name}"
        self.webhook_receiver_container = f"{self.compose_project}-webhook-receiver"
        # localhost, not 127.0.0.1: its host is the passkey RP id, which cannot be an IP address. The HTTP client still
        # talks to 127.0.0.1, where compose publishes the port; the Origin header carries this.
        self.public_base_url = f"http://localhost:{settings.api_port}"
        self.api_port = settings.api_port
        self.api_url = f"http://127.0.0.1:{settings.api_port}/api/v1"


class StackEnvironmentFile:
    """``e2e.env`` in the scratch folder, mode 600: it holds the run's fresh secrets."""

    def __init__(
        self,
        path: Path,
        *,
        addresses: StackAddresses,
        chains: ForkChains,
        accounts: StackAccounts,
        http_client: httpx2.AsyncClient,
    ) -> None:
        self.path = path
        self.addresses = addresses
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
            "PAY_API_PORT": str(self.addresses.api_port),
            "PAY_ENABLED_CHAINS": ",".join(chain.chain_key for chain in self.chains.enabled),
            "PAY_DEFAULT_DESTINATION_ADDRESS": Account.create().address,
            # The account the stack signs up first, on an empty accounts table (an identity column).
            "PAY_OPERATOR_ACCOUNT_IDS": "1",
            # The schedule scenario watches more than one pass for a duplicate invoice.
            "PAY_SCHEDULED_INVOICE_PASS_INTERVAL_SECONDS": "1",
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
            "PAY_ANVIL_BINARY": str(Path.home() / ".foundry/versions/foundry-rs/foundry/v1.8.5/anvil"),
            "PAY_ANVIL_PORT": str(primary.anvil_port),
            "PAY_ANVIL_CHAIN_ID": str(primary.chain_id),
            "PAY_ANVIL_FORK_URL": primary.fork_url,
            "PAY_ANVIL_FORK_BLOCK_NUMBER": str(await self.read_fork_block_number(primary)),
        }
        for chain in self.chains.enabled:
            suffix = chain.chain_key.upper()
            # The one anvil as its service and as its container: two public providers, so every flow needs both to agree.
            settings[f"PAY_RPC_URLS_{suffix}"] = (
                f"http://{chain.anvil_service}:8545,"
                f"http://{self.addresses.compose_project}-{chain.anvil_service}-1:8545"
            )
            settings[f"PAY_FACTORY_ADDRESS_{suffix}"] = ""
            settings[f"PAY_OPERATOR_PRIVATE_KEY_{suffix}"] = self.accounts.format_private_key(self.accounts.operator)
            settings[f"PAY_SWEEPER_PRIVATE_KEYS_{suffix}"] = ",".join(
                self.accounts.format_private_key(account) for account in self.accounts.sweepers
            )
            if second is not None:
                # The mixed stack's feeds are the real ones, over public endpoints: the forks' own would stand still.
                settings[f"PAY_PRICE_RPC_URLS_{suffix}"] = ",".join(chain.live_price_rpc_urls)
        if second is not None:
            settings["PAY_ANVIL_ARBITRUM_PORT"] = str(second.anvil_port)
            settings["PAY_ANVIL_ARBITRUM_FORK_URL"] = second.fork_url
            settings["PAY_ANVIL_ARBITRUM_FORK_BLOCK_NUMBER"] = str(await self.read_fork_block_number(second))
        self.write_lines([f"{name}={value}" for name, value in settings.items()])

    async def read_fork_block_number(self, chain: ForkChain) -> int:
        """The block set for the run, else a head a few seconds back: every backend behind the load-balanced RPC serves
        its header (one did not at the head: "header for hash not found"): 20 Polygon blocks, 80 Arbitrum blocks (0.25 s
        each)."""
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
        self.write_lines([*self.list_lines_without(name), f"{name}={value}"])

    def remove_setting(self, name: str) -> None:
        self.write_lines(self.list_lines_without(name))

    def list_lines_without(self, name: str) -> list[str]:
        return [line for line in self.path.read_text().splitlines() if not line.startswith(f"{name}=")]

    def write_lines(self, lines: list[str]) -> None:
        self.path.touch(mode=0o600)
        self.path.write_text("".join(f"{line}\n" for line in lines))


class StackCompose:
    """``docker compose`` on the stack: its containers and its operator CLI."""

    def __init__(
        self, project: str, *, environment_path: Path, has_second_chain: bool, uses_fork_state_cache: bool,
        runner: CommandRunner, log: FlowLog,
    ) -> None:  # fmt: skip
        self.runner = runner
        self.log = log
        self.added_environment = {"PAY_ENV_FILE": str(environment_path)}
        self.base_arguments = [
            "docker", "compose", "-p", project, "--env-file", str(environment_path),
            *(["-f", "docker-compose.yml", "-f", "e2e/stack/docker-compose.parallel-stack.yml"] if uses_fork_state_cache else []),
            "--profile", "local-chain",
            *(["--profile", "local-arbitrum-chain"] if has_second_chain else []),
        ]  # fmt: skip

    async def run(self, *arguments: str) -> str:
        """``docker compose <arguments>``: its output; raises on a non-zero exit."""
        return await self.runner.run([*self.base_arguments, *arguments], added_environment=self.added_environment)

    async def save_service_logs(self, *services: str, output_path: Path) -> None:
        await self.runner.run_into_file(
            [*self.base_arguments, "logs", "--no-color", *services],
            output_path=output_path,
            added_environment=self.added_environment,
        )

    async def forget_rate_limit_budgets(self) -> None:
        """Drop every per-IP and per-token rate budget in Redis (keys `pay:rate:*`): every request here comes from one
        IP, so without this a scenario inherits what the one before it spent of the 10 writes a minute and fails by
        timing."""
        await self.run(
            "exec", "-T", "redis", "redis-cli", "EVAL",
            "for _, key in ipairs(redis.call('KEYS', ARGV[1])) do redis.call('DEL', key) end return 0", "0", "pay:rate:*",
        )  # fmt: skip

    async def save_coin_logos(self, coingecko_ids: set[str]) -> None:
        """One small PNG as every coin's logo, in Redis before the first page asks: a run needs no CoinGecko, and a logo
        that does not load is a page error."""
        await self.run(
            "exec", "-T", "redis", "redis-cli", "EVAL",
            "local image = ARGV[1]:gsub('..', function(pair) return string.char(tonumber(pair, 16)) end) "
            "for _, key in ipairs(KEYS) do redis.call('SET', key, image) end return #KEYS",
            str(len(coingecko_ids)), *(f"pay:coin_logo:v1:image:{coingecko_id}" for coingecko_id in coingecko_ids),
            # One blue pixel.
            "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
            "0000000c49444154789c63502f3d0500022d01671a0b71ca0000000049454e44ae426082",
        )  # fmt: skip

    async def run_operator_cli(
        self, *arguments: str, input_text: str | None = None, run_options: Sequence[str] = ()
    ) -> tuple[int, str]:
        """``python -m app.cli`` in a one-off watcher container (the api's holds no operator key); the exit
        code and everything it printed (log lines included).
        ``input_text`` goes to its stdin; ``run_options`` (e.g. ``-e NAME=value``) go to ``docker compose run``."""
        outcome = await self.runner.run_for_outcome(
            [*self.base_arguments, "run", "--rm", "-T", *run_options, "watcher", "python", "-m", "app.cli", *arguments],
            added_environment=self.added_environment,
            input_text=input_text,
        )
        self.log.write("operator_cli", arguments=list(arguments), exit_code=outcome.exit_code)
        return outcome.exit_code, outcome.output + outcome.error_output


class GatewayDatabase:
    """Statements through ``psql`` in the stack's postgres container, and what the watcher recorded there about an
    invoice's settlement."""

    def __init__(self, compose: StackCompose, *, api: GatewayAPI) -> None:
        self.compose = compose
        self.api = api

    async def run_sql(self, statement: str) -> str:
        """What psql prints for a statement: columns apart by ``|``, rows by line breaks, nothing else."""
        output = await self.compose.run("exec", "-T", "postgres", "psql", "-U", "pay", "-d", "pay", "-tAc", statement)
        return output.strip()

    async def end_payment_window(self, invoice_id: str) -> None:
        """Five minutes is the shortest lifetime: move the deadline instead of waiting it out."""
        self.check_invoice_id(invoice_id)
        await self.run_sql(f"update invoices set expires_at = now() - interval '1 day' where id = '{invoice_id}'")

    async def expire_invoice_now(self, invoice_id: str, *, signed_out: bool = False) -> dict[str, object]:
        """The invoice once the watcher expired it. ``signed_out`` reads the payer's view, for an invoice of an account
        other than the stack's own."""
        await self.end_payment_window(invoice_id)
        return await self.api.wait_for_invoice(
            invoice_id,
            description="expired",
            condition=lambda current: current["status"] == "expired",
            signed_out=signed_out,
        )

    def check_invoice_id(self, invoice_id: str) -> None:
        """Only a well-formed ``inv_`` id goes into a statement."""
        require(re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id) is not None, message=f"not an invoice id: {invoice_id!r}")

    async def read_account_event_types(self, invoice_id: str) -> list[str]:
        """The invoice's events in the order they were recorded (`account_events`)."""
        self.check_invoice_id(invoice_id)
        rows = await self.run_sql(
            f"SELECT event_type FROM account_events WHERE invoice_id = '{invoice_id}' ORDER BY id"
        )
        return [row for row in rows.splitlines() if row]

    async def wait_for_account_events(self, invoice_id: str, *, expected_types: set[str]) -> list[str]:
        deadline = time.monotonic() + 60
        while missing_types := expected_types - set(recorded_types := await self.read_account_event_types(invoice_id)):
            require(time.monotonic() <= deadline, message=f"{invoice_id}: events {sorted(missing_types)} missing")
            await asyncio.sleep(1)
        return recorded_types

    async def count_operations(self, invoice_id: str, *, kind: str) -> int:
        self.check_invoice_id(invoice_id)
        statement = f"SELECT count(*) FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = '{kind}'"
        return int(await self.run_sql(statement))

    async def read_operation_status(self, operation_id: str) -> str:
        return await self.run_sql(f"SELECT status FROM outgoing_operations WHERE id = {int(operation_id)}")

    async def age_attempts(self, operation_id: str) -> None:
        """Move the operation's attempts past the 5 minutes, which the watcher otherwise waits out
        from the newest one before it decides that another transaction took the nonce."""
        await self.run_sql(
            f"UPDATE outgoing_attempts SET created_at = created_at - interval '6 minutes' WHERE operation_id = {int(operation_id)}"
        )

    async def wait_for_operation_id(self, invoice_id: str, *, kind: str) -> str:
        self.check_invoice_id(invoice_id)
        return await wait_until(
            lambda: self.run_sql(
                f"SELECT id FROM outgoing_operations WHERE invoice_id = '{invoice_id}' AND kind = '{kind}' ORDER BY id LIMIT 1",
            ),
            description=f"{kind} recorded for {invoice_id}",
            timeout_seconds=120,
            poll_interval_seconds=1,
        )

    async def read_invoice_flag(self, invoice_id: str, *, condition: str) -> bool:
        """Whether the invoice's row meets ``condition``, written in SQL."""
        self.check_invoice_id(invoice_id)
        return await self.run_sql(f"SELECT {condition} FROM invoices WHERE id = '{invoice_id}'") == "t"

    async def count_account_events(self, invoice_id: str, *, event_type: str) -> int:
        return (await self.read_account_event_types(invoice_id)).count(event_type)

    async def count_operator_alerts(self, **alert_fields: str) -> int:
        """The ``operator.alert`` events on the operator's account whose data holds those values (``problem_key=...``,
        ``kind=...``)."""
        conditions = "".join(f" AND data->>'{name}' = '{value}'" for name, value in alert_fields.items())
        return int(
            await self.run_sql(
                "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' AND account_id IS NOT NULL"
                + conditions
            )
        )

    async def wait_for_operator_alert(self, problem_key: str, *, timeout_seconds: float) -> float:
        """Seconds until an ``operator.alert`` with ``problem_key`` is recorded on the operator account."""
        started = time.monotonic()
        await wait_until(
            lambda: self.count_operator_alerts(problem_key=problem_key),
            description=f"operator.alert {problem_key}",
            timeout_seconds=timeout_seconds,
        )
        return round(time.monotonic() - started, 1)


class WatcherContainer:
    """The watcher service of the stack, as compose and docker see it."""

    def __init__(
        self,
        compose: StackCompose,
        *,
        environment: StackEnvironmentFile,
        # The watcher's test-only hook (backend settlements/configuration.py): resolutions named `kind:status` raise after
        # the operation's new status is written and before its invoice effect, so the transaction rolls back whole.
        resolve_failure_hook_setting: str = "PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE",
    ) -> None:
        self.compose = compose
        self.environment = environment
        self.resolve_failure_hook_setting = resolve_failure_hook_setting
        self.documents = JSONDocuments()

    async def stop(self) -> None:
        await self.compose.run("stop", "watcher")

    async def start(self) -> None:
        await self.compose.run("start", "watcher")

    async def read_log_records(self, *, message: str) -> list[dict[str, object]]:
        """The watcher's JSON log records with that ``message``."""
        output = await self.compose.run("logs", "--no-color", "--no-log-prefix", "watcher")
        records = [
            self.documents.object_reader.validate_json(line) for line in output.splitlines() if line.startswith("{")
        ]
        return [record for record in records if record.get("message") == message]

    async def read_health(self, container_id: str) -> str:
        health = await self.compose.runner.run(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", container_id]
        )
        return health.strip()

    async def wait_for_health(self, container_id: str, *, status: str, timeout_seconds: float) -> float:
        """Seconds until the watcher container's health is ``status``."""
        started = time.monotonic()
        while (current_status := await self.read_health(container_id)) != status:
            require(
                time.monotonic() - started < timeout_seconds, message=f"watcher health {current_status}, not {status}"
            )
            await asyncio.sleep(2)
        return round(time.monotonic() - started, 1)

    async def restart_with_resolve_failures(self, failing_resolutions: str) -> None:
        """A watcher that fails the named resolutions (``kind:status``) until ``restart_without_resolve_failures``."""
        self.environment.write_setting(self.resolve_failure_hook_setting, value=failing_resolutions)
        await self.recreate()

    async def restart_without_resolve_failures(self) -> None:
        self.environment.remove_setting(self.resolve_failure_hook_setting)
        await self.recreate()

    async def recreate(self) -> None:
        """Made anew, so it reads the stack's settings as they are now."""
        await self.compose.run("up", "-d", "--no-deps", "--force-recreate", "watcher")

    async def wait_for_injected_resolve_failure(self, operation_id: str, *, timeout_seconds: float) -> int:
        """Wait until the watcher logged the hook's failure for that operation; how many times it has so far."""
        deadline = time.monotonic() + timeout_seconds
        while True:
            failures = [
                record
                for record in await self.read_log_records(
                    message="One step of an outgoing operation failed; the others went on, it is retried next pass"
                )
                if str(record.get("operation_id")) == operation_id
                and self.resolve_failure_hook_setting in self.documents.format_line(record)
            ]
            if failures:
                return len(failures)
            require(
                time.monotonic() < deadline, message=f"operation {operation_id}: no injected resolve failure logged"
            )
            await asyncio.sleep(3)


class WebhookReceiverContainer:
    """Starts and stops the receiver and reads what reached it. A record is one POST: ``path``, ``headers``, ``body`` as
    sent and ``answered_status``; ``discord`` is true on the ones sent to its Discord stand-in."""

    def __init__(
        self,
        container_name: str,
        *,
        network_name: str,
        image: str,
        runner: CommandRunner,
        log: FlowLog,
        deleted_discord_webhook_id: str = "876543210987654321",
    ) -> None:
        self.container_name = container_name
        self.deleted_discord_webhook_id = deleted_discord_webhook_id
        self.network_name = network_name
        self.image = image
        self.path = "/hooks/pay?source=e2e"
        self.url = f"http://{self.container_name}:8080{self.path}"
        self.runner = runner
        self.log = log
        self.documents = JSONDocuments()

    async def start(self, *, receiver_environment: Mapping[str, str]) -> None:
        """In a container on the stack's egress network (the api's way out), configured by ``receiver_environment`` (the
        receiver's docstring names the variables)."""
        environment_arguments = [
            argument for name, value in receiver_environment.items() for argument in ("--env", f"{name}={value}")
        ]
        await self.runner.run([
            "docker", "run", "-d", "--rm", "--name", self.container_name, "--network", self.network_name,
            *environment_arguments,
            # As an argument, not a bind mount: the image's user cannot read a file owned by the host's user.
            "--entrypoint", "python", self.image, "-c", (Path(__file__).parent / "webhook_receiver.py").read_text(),
        ])  # fmt: skip

    async def stop(self) -> None:
        """Whether or not it runs."""
        await self.runner.run_for_outcome(["docker", "rm", "-f", self.container_name])

    async def read_records(self) -> list[dict[str, object]]:
        arguments = ["docker", "exec", self.container_name, "cat", "/tmp/webhook_received.jsonl"]  # noqa: S108
        if (outcome := await self.runner.run_for_outcome(arguments)).exit_code != 0:
            raise subprocess.CalledProcessError(outcome.exit_code, arguments, outcome.output, outcome.error_output)
        return [
            self.documents.object_reader.validate_json(line) for line in outcome.output.splitlines() if line.strip()
        ]

    def read_record_type(self, record: dict[str, object]) -> str:
        """The event type in the delivery's body, or ``discord``."""
        if record.get("discord"):
            return "discord"
        return str(self.read_body(record).get("type"))

    def read_body(self, record: dict[str, object]) -> dict[str, object]:
        return self.documents.object_reader.validate_json(str(record["body"]))

    def select_records(self, records: list[dict[str, object]], *, event_type: str) -> list[dict[str, object]]:
        return [record for record in records if self.read_record_type(record) == event_type]

    def select_records_about(
        self, records: list[dict[str, object]], *, event_type: str, object_name: str, object_id: str
    ) -> list[dict[str, object]]:
        """The deliveries of ``event_type`` whose ``data`` holds that object (``invoice``, ``deposit_address``). An
        earlier scenario's retried delivery, or another invoice's, can land on the receiver too."""
        return [
            record
            for record in self.select_records(records, event_type=event_type)
            if self.documents.read_value(self.read_body(record), "data", object_name, "id") == object_id
        ]

    async def wait_for_records(
        self,
        *,
        description: str,
        condition: Callable[[list[dict[str, object]]], bool],
        timeout_seconds: float = 180,
    ) -> list[dict[str, object]]:
        """Every record so far, once ``condition`` holds for them."""
        deadline = time.monotonic() + timeout_seconds
        while not condition(records := await self.read_records()):
            if time.monotonic() > deadline:
                received = [(self.read_record_type(record), record["answered_status"]) for record in records]
                self.log.write("timeout", waiting_for=description, received=received)
                raise AssertionError(f"webhook receiver: no {description} in {timeout_seconds} s")
            await asyncio.sleep(1)
        return records

    async def start_failing_once(self) -> None:
        """Answering 500 to the first ``invoice.paid`` of each webhook-id; as Discord, 429 once to the first
        "Paid" message and 404 to ``deleted_discord_webhook_id``."""
        await self.start(
            receiver_environment={
                "WEBHOOK_RECEIVER_FAIL_ONCE_TYPES": "invoice.paid",
                "DISCORD_RECEIVER_DELETED_WEBHOOK_IDS": self.deleted_discord_webhook_id,
                "DISCORD_RECEIVER_RATE_LIMIT_ONCE_TEXT": "**Paid**",
            }
        )

    def check_signatures(self, records: list[dict[str, object]], *, webhook_secret: str) -> None:
        """Every delivery verifies under the account's secret (Standard Webhooks); the verifier raises on one that does
        not."""
        webhook_verifier = Webhook(webhook_secret)
        for record in records:
            headers = self.documents.read_object(record, "headers")
            webhook_verifier.verify(str(record["body"]), {name: str(value) for name, value in headers.items()})

    def read_webhook_ids(self, records: list[dict[str, object]]) -> set[str]:
        return {str(self.documents.read_value(record, "headers", "webhook-id")) for record in records}


class MerchantAccount(BaseModel):
    """An account a scenario signed up for itself, with its own API token and webhook."""

    api_token: str
    webhook_secret: str
    # What its browser sends on account routes.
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
        self.log = FlowLog(scratch_folder)
        self.http_client = httpx2.AsyncClient(timeout=120)
        self.runner = CommandRunner(scratch_folder / "commands.log")
        self.environment = StackEnvironmentFile(
            scratch_folder / "e2e.env",
            addresses=self.addresses,
            chains=self.chains,
            accounts=self.accounts,
            http_client=self.http_client,
        )
        self.compose = StackCompose(
            self.addresses.compose_project,
            environment_path=self.environment.path,
            has_second_chain=self.chains.second is not None,
            uses_fork_state_cache=bool(self.settings.fork_state_network),
            runner=self.runner,
            log=self.log,
        )
        # One per forked network, by chain key; ``chain`` is the one the scenarios run on.
        self.clients = {
            network.chain_key: ForkChainClient(network, http_client=self.http_client, accounts=self.accounts)
            for network in self.chains.enabled
        }
        self.chain = self.clients[self.chains.primary.chain_key]
        self.api = GatewayAPI(
            self.addresses.api_url,
            network=self.chains.primary,
            http_client=self.http_client,
            forget_rate_limit_budgets=self.compose.forget_rate_limit_budgets,
            log=self.log,
        )
        self.database = GatewayDatabase(self.compose, api=self.api)
        self.watcher = WatcherContainer(self.compose, environment=self.environment)
        self.passkey_session = AccountPasskeySession(self.addresses.public_base_url)
        self.webhook_receiver = WebhookReceiverContainer(
            self.addresses.webhook_receiver_container,
            network_name=f"{self.addresses.compose_project}_egress",
            image=self.addresses.backend_image,
            runner=self.runner,
            log=self.log,
        )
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
        if not scenarios:
            raise ValueError("the flow has no scenarios to run")
        self.scratch_folder.mkdir(parents=True, exist_ok=True)
        self.environment.path.unlink(missing_ok=True)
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
            results_text = JSONDocuments().format_indented(results)
            (self.scratch_folder / "e2e_results.json").write_text(results_text)
            if not self.keep_stack:
                await self.stop()
            await self.http_client.aclose()
        print(results_text)  # noqa: T201
        return 0 if all(result["passed"] for result in results.values()) else 1

    async def run_browser_scenarios(self, choose_scenarios: Callable[[Browser], Scenarios]) -> int:
        """``run_scenarios`` with one headless Chromium for the sign-up and every scenario."""
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                return await self.run_scenarios(choose_scenarios(browser), browser=browser)
            finally:
                await browser.close()

    def describe_failure(self, error: Exception) -> str:
        """The failure's message; for steps that ran at once (a task group), each failed one's."""
        match error:
            case ExceptionGroup(exceptions=failures):
                return "; ".join(self.describe_failure(failure) for failure in failures)
        return str(error)

    async def start(self, browser: Browser | None) -> None:
        """Start the anvil(s), deploy the factory on each with forge script, then the rest; sign up the account."""
        await self.environment.create()
        await self.compose.run("build")
        await self.compose.run("up", "-d", "--wait", *self.list_anvil_services())
        for network in self.chains.enabled:
            self.factory_addresses[network.chain_key] = await self.deploy_factory(self.clients[network.chain_key])
        for network in self.chains.enabled:
            self.environment.write_setting(
                f"PAY_FACTORY_ADDRESS_{network.chain_key.upper()}", value=self.factory_addresses[network.chain_key]
            )
        # Named services only: the anvils (and the factories on them) must not be recreated.
        await self.compose.run("up", "-d", "--wait", "postgres", "redis", "migrate", "api", "watcher")
        await self.compose.save_coin_logos(
            {asset["coingecko_id"] for table in self.chains.tables.values() for asset in table["assets"]}
        )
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
            [str(Path.home() / ".foundry/bin/forge"), "script", "--root", "contracts",
             "contracts/script/DeployDepositForwarderFactory.s.sol:DeployDepositForwarderFactory",
             "--rpc-url", client.anvil_url, "--broadcast", "--private-key",
             self.accounts.format_private_key(self.accounts.factory_deployer)],
            added_environment=forge_environment,
        )  # fmt: skip
        if (factory_match := re.search(r"DepositForwarderFactory: (0x[0-9a-fA-F]{40})", deploy_output)) is None:
            raise AssertionError(f"forge script printed no factory address on {network.chain_key}")
        return factory_match.group(1)

    async def warm_fork_state(self, client: ForkChainClient) -> None:
        """Read every Chainlink feed, Multicall3 and the tokens once through the anvil: a fork fetches remote state
        lazily and the first feed read took 34 s, past the API's RPC timeout. Then fund the operator and
        every local account with the native coin and give the USDC holder gas."""
        network = client.network
        table = self.chains.tables[network.chain_key]
        feed_addresses = [table["eur_usd_feed"], *(asset["usd_feed"] for asset in table["assets"])]
        if table.get("sequencer_uptime_feed"):
            feed_addresses.append(table["sequencer_uptime_feed"])
        token_addresses = [asset["token_address"] for asset in table["assets"] if asset["token_address"]]
        calls = [(feed, selector) for feed in feed_addresses for selector in ("0xfeaf968c", "0x313ce567")]
        calls += [
            (token, "0x70a08231" + encode(["address"], [self.accounts.operator.address]).hex())
            for token in token_addresses
        ]
        calls.append(("0xcA11bde05977b3631167028862bE2a173976CA11", "0x42cbb15c"))
        for target, data in calls:
            await client.call("eth_call", {"to": target, "data": data}, "latest")
        # Dev account #0 (the refund key) carries an EIP-7702 delegation on mainnet to a contract that forwards what it
        # receives: a native top-up from the treasury would leave at once. The fork drops it.
        await client.call("anvil_setCode", self.accounts.operator.address, "0x")
        await client.call("anvil_impersonateAccount", network.usdc_holder_address)
        await client.call("anvil_setBalance", network.usdc_holder_address, hex(10 * network.native_unit_wei))
        for funded_address in [self.accounts.operator.address, *self.accounts.by_address]:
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
                return await self.passkey_session.sign_up_on_page(
                    await browser_context.new_page(), username=username, payout_address=payout_address
                )
            finally:
                await browser_context.close()
        except (AssertionError, PlaywrightError) as error:
            raise AssertionError(f"account sign-up failed: {error}") from error

    async def check_operator_account_signed_up(self) -> None:
        """The stack's account must be the one ``PAY_OPERATOR_ACCOUNT_IDS`` names, or no refund or operator alert
        scenario can pass."""
        operator_account_id = self.environment.read_setting("PAY_OPERATOR_ACCOUNT_IDS")
        operator_account_payout_address = await self.database.run_sql(
            f"SELECT payout_address FROM accounts WHERE id = {operator_account_id}"
        )
        require(
            operator_account_payout_address.lower() == self.operator_destination_address.lower(),
            message=f"account {operator_account_id} (PAY_OPERATOR_ACCOUNT_IDS) is not the stack's signed-up account",
        )

    def create_username(self) -> str:
        return f"e2e_{secrets.token_hex(4)}"

    async def sign_up_merchant(self, payout_address: str) -> MerchantAccount:
        """A fresh account in a throwaway browser, its API token and its webhook (pointing at the receiver), made on
        /settings."""
        async with self.passkey_session.open_new_account_page(
            username=self.create_username(), payout_address=payout_address
        ) as page:
            await page.goto(f"{self.addresses.public_base_url}/settings")
            settings_page = AccountSettingsPage(page)
            api_token = await settings_page.make_api_token()
            await settings_page.close_sheet()
            webhook_secret = await settings_page.set_webhook(self.webhook_receiver.url)
            session_token = await self.passkey_session.read_session_token(page.context)
        return MerchantAccount(
            api_token=api_token,
            webhook_secret=webhook_secret,
            session_headers=self.passkey_session.build_request_headers(session_token),
        )

    async def stop(self) -> None:
        await self.compose.save_service_logs(
            "api", "watcher", *self.list_anvil_services(), output_path=self.scratch_folder / "stack.log"
        )
        await self.compose.run("down", "-v")
