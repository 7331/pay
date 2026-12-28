"""The stack's watcher: stopping, restarting and reading it."""

import asyncio
import time

from fork_stack import ForkStack
from json_documents import JSONDocuments

# The watcher's test-only hook (backend settlements/configuration.py): resolutions named `kind:status` raise after the
# operation's new status is written and before its invoice effect, so the transaction rolls back whole.
RESOLVE_FAILURE_HOOK_SETTING = "PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE"


class WatcherContainer:
    """The watcher service of the stack, as compose and docker see it."""

    def __init__(self, stack: ForkStack) -> None:
        self.checks = stack.checks
        self.compose = stack.compose
        self.runner = stack.runner
        self.environment = stack.environment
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
        health = await self.runner.run(["docker", "inspect", "--format", "{{.State.Health.Status}}", container_id])
        return health.strip()

    async def wait_for_health(self, container_id: str, *, status: str, timeout_seconds: float) -> float:
        """Seconds until the watcher container's health is ``status``."""
        started = time.monotonic()
        while (current_status := await self.read_health(container_id)) != status:
            self.checks.require(
                time.monotonic() - started < timeout_seconds, message=f"watcher health {current_status}, not {status}"
            )
            await asyncio.sleep(2)
        return round(time.monotonic() - started, 1)

    async def restart_with_resolve_failures(self, failing_resolutions: str) -> None:
        """Rewrite the hook's line of the stack's env file (empty: no line) and recreate the watcher on it: a restart."""
        kept_lines = [
            line
            for line in self.environment.path.read_text().splitlines()
            if not line.startswith(f"{RESOLVE_FAILURE_HOOK_SETTING}=")
        ]
        if failing_resolutions:
            kept_lines.append(f"{RESOLVE_FAILURE_HOOK_SETTING}={failing_resolutions}")
        self.environment.path.write_text("".join(f"{line}\n" for line in kept_lines))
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
                and RESOLVE_FAILURE_HOOK_SETTING in self.documents.format_line(record)
            ]
            if failures:
                return len(failures)
            self.checks.require(
                time.monotonic() < deadline, message=f"operation {operation_id}: no injected resolve failure logged"
            )
            await asyncio.sleep(3)
