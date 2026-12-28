"""The fork state cache (e2e/fork_state_cache.py) and the network the stacks' anvils reach it on."""

import asyncio
from pathlib import Path

from command_runner import CommandRunner

READY_TIMEOUT_SECONDS = 30
# Beside the lanes' own (parallel_flow_lane.py).
NETWORK_SUBNET = "10.207.0.0/26"


class ForkStateCacheContainer:
    """Starts and stops the cache. ``url`` is for containers on ``network_name``; the host cannot reach it."""

    def __init__(self, name: str, *, image: str, upstream_url: str, runner: CommandRunner) -> None:
        self.container_name = name
        self.network_name = f"{name}-network"
        self.url = f"http://{name}:8545"
        self.image = image
        self.upstream_url = upstream_url
        self.runner = runner

    async def start(self) -> None:
        await self.stop()
        await self.runner.run(["docker", "network", "create", "--subnet", NETWORK_SUBNET, self.network_name])
        await self.runner.run([
            "docker", "run", "-d", "--rm", "--name", self.container_name, "--network", self.network_name,
            "--env", f"FORK_STATE_CACHE_UPSTREAM_URL={self.upstream_url}",
            "--entrypoint", "python", self.image, "-c", self.read_cache_source(),
        ])  # fmt: skip
        async with asyncio.timeout(READY_TIMEOUT_SECONDS):
            while not await self.read_counts():
                await asyncio.sleep(0.5)

    async def stop(self) -> None:
        """Whether or not it runs."""
        await self.runner.run_for_outcome(["docker", "rm", "-f", self.container_name])
        await self.runner.run_for_outcome(["docker", "network", "rm", self.network_name])

    async def read_counts(self) -> str:
        """How often the cache was asked and how often it asked the endpoint, as JSON; empty while it does not answer."""
        read_script = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8545').read().decode())"
        outcome = await self.runner.run_for_outcome(
            ["docker", "exec", self.container_name, "python", "-c", read_script]
        )
        return outcome.output.strip() if outcome.exit_code == 0 else ""

    def read_cache_source(self) -> str:
        return (Path(__file__).resolve().parent / "fork_state_cache.py").read_text()
