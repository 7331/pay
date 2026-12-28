"""Every flow on the fork stack at once, run by hand before a release:

    uv run --project backend --with-editable sdk/python python e2e/run_all_flows.py [--groups 8] [--scratch-folder DIR]

``polygon_fork_flow.py``'s scenarios are dealt out over ``--groups`` stacks, the longest first, beside the browser and
SDK flows; ``mixed_network_flow.py`` comes last and alone, since it reads live prices and cannot run in the others'
quiet network. Each flow's log and results are in its folder in the scratch folder, and the exit code is 0 when all
passed.
"""

import argparse
import asyncio
import os
from pathlib import Path
import secrets
import shutil
import signal
import sys
import tempfile

from command_runner import REPOSITORY_ROOT, CommandRunner
from fork_stack import ForkStack
from json_documents import JSONDocuments
from polygon_fork_flow import PolygonForkScenarios
from pydantic import BaseModel
from quiet_network import PortForwarder
import uvloop

IMAGE = "pay-7331-backend:e2e-lanes"
CACHE_NAME = "pay-7331-e2e-fork-state-cache"
LANE_START_INTERVAL_SECONDS = 3
# How long the longer scenarios take; any other is short. Only the dealing depends on it.
LONG_SCENARIO_SECONDS = {
    "scenario_refund_attempt_abandoned": 110,
    "scenario_refund_needs_owner_applied_once_after_a_failed_resolve": 80,
    "scenario_reconcile_alerts_and_watcher_health": 275,
    "scenario_invoice_schedules": 170,
    "scenario_discord_messages_for_invoice_events": 155,
    "scenario_treasury_allowance_exhausted_alerts_once": 145,
    "scenario_sweeper_used_elsewhere_is_frozen": 140,
    "scenario_merchant_operations": 115,
    "scenario_retired_sweeper_returns_to_the_treasury": 90,
    "scenario_treasury_tops_up_a_drained_refund_key": 90,
    "scenario_refund_final_applied_once_after_a_failed_resolve": 80,
    "scenario_static_deposit_address": 75,
    "scenario_stray_payment_past_the_block_scan_then_attributed": 70,
    "scenario_refunds_wait_for_a_price_then_go_once": 70,
    "scenario_treasury_tops_up_a_sweeper_with_no_gas": 60,
    "scenario_payment_reorged_out_before_finality": 60,
    "scenario_token_payment_reorged_to_another_log_index": 50,
    "scenario_skipped_token_on_a_lapsed_underpaid_invoice_is_not_late": 45,
    "scenario_frozen_token_skipped_by_hand": 50,
}
SHORT_SCENARIO_SECONDS = 20
# A scenario that builds on what another one left on its stack, by name, and that other one.
EARLIER_SCENARIOS = {
    "scenario_treasury_allowance_exhausted_alerts_once": "scenario_treasury_tops_up_a_drained_refund_key",
}
READY_TIMEOUT_SECONDS = 30
# Beside the lanes' own (``ParallelFlowLane``).
NETWORK_SUBNET = "10.207.0.0/26"


class LaneFlow(BaseModel):
    """One run of a flow script. ``scenario_names`` empty: all it has."""

    name: str
    script: str
    scenario_names: list[str] = []
    fork_chain: str = "polygon"


class ParallelFlowLane:
    """One flow with a stack name and ports of its own. It is a process with its own scratch folder, where its log,
    results and terminal output (``stdout.log``) stay. ``in_quiet_network``: in a network of its own, which other
    lanes' containers do not disturb and which reaches nothing but the lane's stack (``quiet_network.py``)."""

    def __init__(
        self,
        number: int,
        *,
        flow: LaneFlow,
        scratch_folder: Path,
        shared_environment: dict[str, str],
        in_quiet_network: bool,
    ) -> None:
        self.flow = flow
        self.scratch_folder = scratch_folder
        self.in_quiet_network = in_quiet_network
        api_port, anvil_port, anvil_arbitrum_port = 18100 + number, 18600 + 2 * number, 18601 + 2 * number
        self.ports = [api_port, anvil_port]
        self.environment = {
            **shared_environment,
            "PAY_E2E_STACK_NAME": f"e2e-lane-{number}",
            "PAY_E2E_API_PORT": str(api_port),
            "PAY_E2E_ANVIL_PORT": str(anvil_port),
            "PAY_E2E_ANVIL_ARBITRUM_PORT": str(anvil_arbitrum_port),
            # docker-compose.parallel-stack.yml; 10.207.0.0 is the fork state cache's.
            "PAY_E2E_INTERNAL_SUBNET": f"10.207.{number}.0/26",
            "PAY_E2E_EGRESS_SUBNET": f"10.207.{number}.64/26",
        }

    async def run(self) -> dict[str, object]:
        """What the flow's ``e2e_results.json`` holds, and its exit code."""
        if not self.in_quiet_network:
            return await self.run_flow(command_prefix=[])
        # Its own short path: a unix socket's has at most 107 characters.
        with tempfile.TemporaryDirectory(prefix="pay-e2e-") as socket_folder:
            # Root needs no user namespace, and in one it could not signal a container's process, as a scenario does.
            user_namespace = [] if os.geteuid() == 0 else ["--map-root-user"]
            command_prefix = [
                "unshare", *user_namespace, "--net", sys.executable, "e2e/quiet_network.py", socket_folder,
                ",".join(map(str, self.ports)),
            ]  # fmt: skip
            forwarder = PortForwarder(Path(socket_folder), ports=self.ports)
            listeners = forwarder.listen_on_sockets()
            async with asyncio.TaskGroup() as task_group:
                forwarding = task_group.create_task(forwarder.serve_host_side(listeners))
                results = await self.run_flow(command_prefix=command_prefix)
                forwarding.cancel()
            return results

    async def run_flow(self, *, command_prefix: list[str]) -> dict[str, object]:
        flow_folder = self.scratch_folder / self.flow.name
        # An earlier run's.
        shutil.rmtree(flow_folder, ignore_errors=True)
        flow_folder.mkdir(parents=True)
        environment = {**self.environment, "PAY_E2E_FORK_CHAIN": self.flow.fork_chain}
        with (flow_folder / "stdout.log").open("w") as output_file:
            process = await asyncio.create_subprocess_exec(
                "env", *(f"{name}={value}" for name, value in environment.items()), *command_prefix,
                sys.executable, f"e2e/{self.flow.script}", "--scratch-folder", str(flow_folder),
                *(argument for name in self.flow.scenario_names for argument in ("--scenario", name)),
                cwd=REPOSITORY_ROOT, stdout=output_file, stderr=output_file,
                # Out of the terminal's process group: a Ctrl-C reaches the flow once, from here, and it cleans up.
                start_new_session=True,
            )  # fmt: skip
            try:
                exit_code = await process.wait()
            except asyncio.CancelledError:
                process.send_signal(signal.SIGINT)
                await process.wait()
                raise
        results_path = flow_folder / "e2e_results.json"
        scenarios = (
            JSONDocuments().object_reader.validate_json(results_path.read_text()) if results_path.exists() else {}
        )
        return {"exit_code": exit_code, "scenarios": scenarios}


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
            "--entrypoint", "python", self.image, "-c", (Path(__file__).parent / "fork_state_cache.py").read_text(),
        ])  # fmt: skip
        async with asyncio.timeout(READY_TIMEOUT_SECONDS):
            while not await self.read_counts():
                await asyncio.sleep(0.5)

    async def stop(self) -> None:
        """Whether or not it runs."""
        await self.runner.run_for_outcome(["docker", "rm", "-f", self.container_name])
        await self.runner.run_for_outcome(["docker", "network", "rm", self.network_name])

    async def read_counts(self) -> str:
        """How often the cache was asked and how often it asked the endpoint, as JSON; empty while it does not
        answer."""
        read_script = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8545').read().decode())"
        outcome = await self.runner.run_for_outcome(
            ["docker", "exec", self.container_name, "python", "-c", read_script]
        )
        return outcome.output.strip() if outcome.exit_code == 0 else ""


class AllFlowsRun:
    def __init__(self, scratch_folder: Path, *, group_count: int) -> None:
        self.scratch_folder = scratch_folder
        self.group_count = group_count
        self.runner = CommandRunner(scratch_folder / "commands.log")

    async def run(self) -> int:
        self.scratch_folder.mkdir(parents=True, exist_ok=True)
        # Before the stacks' forge scripts, which would each fetch missing ones at the same moment.
        await self.runner.run(["git", "submodule", "update", "--init", "--recursive"])
        # The one that builds the image; every stack's own build then finds each layer made.
        await self.runner.run(["docker", "build", "-t", IMAGE, "-f", "backend/Dockerfile", "."])
        stack = ForkStack(self.scratch_folder, keep_stack=False)
        try:
            scenario_names = list(PolygonForkScenarios(stack).scenarios())
            fork_block_number = await stack.environment.read_fork_block_number(stack.chains.polygon)
        finally:
            await stack.http_client.aclose()
        cache = ForkStateCacheContainer(
            CACHE_NAME, image=IMAGE, upstream_url=stack.chains.polygon.fork_url, runner=self.runner
        )
        try:
            await cache.start()
            shared_environment = {
                "PAY_E2E_POLYGON_FORK_URL": cache.url,
                "PAY_E2E_POLYGON_FORK_BLOCK_NUMBER": str(fork_block_number),
                "PAY_E2E_FORK_STATE_NETWORK": cache.network_name,
                "PAY_E2E_ACCOUNT_SEED": secrets.token_hex(32),
            }
            results = await self.run_lanes(self.plan_lanes(scenario_names), shared_environment=shared_environment)
            mixed_flow = LaneFlow(name="mixed_network", script="mixed_network_flow.py", fork_chain="mixed")
            results[mixed_flow.name] = await ParallelFlowLane(
                1,
                flow=mixed_flow,
                scratch_folder=self.scratch_folder,
                shared_environment=shared_environment,
                in_quiet_network=False,
            ).run()
            cache_counts = await cache.read_counts()
        finally:
            await cache.stop()
        return self.report(results, scenario_names=scenario_names, cache_counts=cache_counts)

    def plan_lanes(self, scenario_names: list[str]) -> list[LaneFlow]:
        """The groups' scenarios keep the flow's own order: ``ForkStack`` runs them so whatever order they are named
        in."""
        bundles = [
            [name, *(later for later, earlier in EARLIER_SCENARIOS.items() if earlier == name)]
            for name in scenario_names
            if name not in EARLIER_SCENARIOS
        ]
        groups: list[list[str]] = [[] for _ in range(self.group_count)]
        for bundle in sorted(bundles, key=self.estimate_seconds, reverse=True):
            min(groups, key=self.estimate_seconds).extend(bundle)
        return [
            *(
                LaneFlow(name=f"fork_{number}", script="polygon_fork_flow.py", scenario_names=group)
                for number, group in enumerate(groups, start=1)
                if group
            ),
            LaneFlow(name="browser", script="browser_flow.py"),
            LaneFlow(name="python_sdk", script="python_sdk_flow.py"),
        ]

    def estimate_seconds(self, scenario_names: list[str]) -> int:
        return sum(LONG_SCENARIO_SECONDS.get(name, SHORT_SCENARIO_SECONDS) for name in scenario_names)

    async def run_lanes(
        self, flows: list[LaneFlow], *, shared_environment: dict[str, str]
    ) -> dict[str, dict[str, object]]:
        """Started a little apart, so the first anvil has filled the cache before the last one asks."""
        async with asyncio.TaskGroup() as task_group:
            tasks = {}
            for number, flow in enumerate(flows, start=1):
                lane = ParallelFlowLane(
                    number, flow=flow, scratch_folder=self.scratch_folder, shared_environment=shared_environment,
                    in_quiet_network=True,
                )  # fmt: skip
                tasks[flow.name] = task_group.create_task(lane.run())
                await asyncio.sleep(LANE_START_INTERVAL_SECONDS)
        return {name: task.result() for name, task in tasks.items()}

    def report(self, results: dict[str, dict[str, object]], *, scenario_names: list[str], cache_counts: str) -> int:
        """Print each flow's outcome and every failure; the exit code."""
        documents = JSONDocuments()
        passed_names: set[str] = set()
        failures = []
        for flow_name, flow_results in results.items():
            scenarios = {
                name: documents.read_object(flow_results, "scenarios", name)
                for name in documents.read_object(flow_results, "scenarios")
            }
            passed_here = {name for name, scenario in scenarios.items() if scenario["passed"] is True}
            passed_names |= passed_here
            print(f"{flow_name}: exit {flow_results['exit_code']}, passed {len(passed_here)} of {len(scenarios)}")  # noqa: T201
            failures += [
                f"{flow_name} {name}: {scenarios[name].get('error')}" for name in scenarios.keys() - passed_here
            ]
            if flow_results["exit_code"] != 0 and passed_here == set(scenarios):
                failures.append(f"{flow_name} ended with exit code {flow_results['exit_code']}; see its stdout.log")
        failures += [
            f"{name} did not run"
            for name in scenario_names
            if name not in passed_names and not any(name in failure for failure in failures)
        ]
        print(f"fork state cache: {cache_counts}")  # noqa: T201
        print("\n".join(failures) or f"all passed, {len(passed_names)} scenarios")  # noqa: T201
        return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Every flow on the fork stack at once, run by hand before a release:")
    parser.add_argument("--groups", type=int, default=8, help="how many stacks share the Polygon fork flow's scenarios")
    parser.add_argument(
        "--scratch-folder", type=Path, default=Path(tempfile.gettempdir()) / "pay-7331-e2e" / "run_all_flows"
    )
    options = parser.parse_args()
    all_flows_run = AllFlowsRun(options.scratch_folder.resolve(), group_count=options.groups)
    sys.exit(uvloop.run(all_flows_run.run()))
