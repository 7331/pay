"""The e2e stack's own Compose project."""

from collections.abc import Sequence
from pathlib import Path

from command_runner import CommandRunner
from flow_log import FlowLog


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
            *(["-f", "docker-compose.yml", "-f", "e2e/docker-compose.fork-state-cache.yml"] if uses_fork_state_cache else []),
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

    async def run_operator_cli(
        self, *arguments: str, input_text: str | None = None, run_options: Sequence[str] = ()
    ) -> tuple[int, str]:
        """``python -m app.cli`` in a one-off watcher container (the api's holds no operator key, 2026-10-13); the exit
        code and everything it printed (log lines included).
        ``input_text`` goes to its stdin; ``run_options`` (e.g. ``-e NAME=value``) go to ``docker compose run``."""
        outcome = await self.runner.run_for_outcome(
            [*self.base_arguments, "run", "--rm", "-T", *run_options, "watcher", "python", "-m", "app.cli", *arguments],
            added_environment=self.added_environment,
            input_text=input_text,
        )
        self.log.write("operator_cli", arguments=list(arguments), exit_code=outcome.exit_code)
        return outcome.exit_code, outcome.output + outcome.error_output
