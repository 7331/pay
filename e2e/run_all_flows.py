"""Every flow on the fork stack at once, run by hand before a release:

    uv run --project backend --with-editable sdk/python python e2e/run_all_flows.py [--groups 6] [--scratch-folder DIR]

The scenarios of ``polygon_fork_flow.py`` are dealt out over ``--groups`` stacks, the longest first, beside one stack for
``browser_flow.py`` and one for ``python_sdk_flow.py``. Most of a run is waiting (the longest scenarios sit out the
watcher's five minutes), so side by side it lasts about as long as its longest scenarios. ``mixed_network_flow.py`` comes
last and alone: it reads live prices, so it cannot run in the quiet network of the others (``quiet_network.py``).

The Polygon anvils fork one block through one cache (``fork_state_cache.py``), so all of them cost the public endpoint what
one does. The mixed flow's Arbitrum fork and live prices go to the public endpoints as before.

Each flow's log, results and output are in its folder in the scratch folder. The exit code is 0 when every scenario ran
and passed; ``--scenario`` of the flow itself repeats a single one. Ctrl-C ends the flows, and each removes its stack.
"""

import argparse
import asyncio
from pathlib import Path
import secrets
import sys
import tempfile

from command_runner import CommandRunner
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from fork_state_cache_container import ForkStateCacheContainer
from json_documents import JsonDocuments
from parallel_flow_lane import LaneFlow, ParallelFlowLane
from polygon_fork_flow import PolygonForkScenarios
import uvloop

IMAGE = "pay-7331-backend:e2e-lanes"
CACHE_NAME = "pay-7331-e2e-fork-state-cache"
LANE_START_INTERVAL_SECONDS = 3
# How long the longer scenarios took on 2026-12-28; any other is short. Only the dealing depends on it.
LONG_SCENARIO_SECONDS = {
    "scenario_refund_attempt_abandoned": 355,
    "scenario_refund_needs_owner_applied_once_after_a_failed_resolve": 340,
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
            fork_block_number = await stack.environment.read_fork_block_number(ForkChains(ForkStackSettings()).polygon)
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
            mixed_lane = ParallelFlowLane(
                1,
                flows=[LaneFlow(name="mixed_network", script="mixed_network_flow.py", fork_chain="mixed")],
                scratch_folder=self.scratch_folder,
                shared_environment=shared_environment,
                in_quiet_network=False,
            )
            results |= await mixed_lane.run()
            cache_counts = await cache.read_counts()
        finally:
            await cache.stop()
        return self.report(results, scenario_names=scenario_names, cache_counts=cache_counts)

    def plan_lanes(self, scenario_names: list[str]) -> list[list[LaneFlow]]:
        """The groups' scenarios keep the flow's own order: ``ForkStack`` runs them so whatever order they are named in."""
        bundles = [
            [name, *(later for later, earlier in EARLIER_SCENARIOS.items() if earlier == name)]
            for name in scenario_names
            if name not in EARLIER_SCENARIOS
        ]
        groups: list[list[str]] = [[] for _ in range(self.group_count)]
        for bundle in sorted(bundles, key=self.estimate_seconds, reverse=True):
            min(groups, key=self.estimate_seconds).extend(bundle)
        fork_lanes = [
            [LaneFlow(name=f"fork_{number}", script="polygon_fork_flow.py", scenario_names=group)]
            for number, group in enumerate(groups, start=1)
            if group
        ]
        return [
            *fork_lanes,
            [LaneFlow(name="browser", script="browser_flow.py")],
            [LaneFlow(name="python_sdk", script="python_sdk_flow.py")],
        ]

    def estimate_seconds(self, scenario_names: list[str]) -> int:
        return sum(LONG_SCENARIO_SECONDS.get(name, SHORT_SCENARIO_SECONDS) for name in scenario_names)

    async def run_lanes(
        self, lanes: list[list[LaneFlow]], *, shared_environment: dict[str, str]
    ) -> dict[str, dict[str, object]]:
        """Started a little apart, so the first anvil has filled the cache before the last one asks."""
        async with asyncio.TaskGroup() as task_group:
            tasks = []
            for number, flows in enumerate(lanes, start=1):
                lane = ParallelFlowLane(
                    number, flows=flows, scratch_folder=self.scratch_folder, shared_environment=shared_environment,
                    in_quiet_network=True,
                )  # fmt: skip
                tasks.append(task_group.create_task(lane.run()))
                await asyncio.sleep(LANE_START_INTERVAL_SECONDS)
        return {name: flow_results for task in tasks for name, flow_results in task.result().items()}

    def report(self, results: dict[str, dict[str, object]], *, scenario_names: list[str], cache_counts: str) -> int:
        """Print each flow's outcome and every failure; the exit code."""
        documents = JsonDocuments()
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
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--groups", type=int, default=6, help="how many stacks share the Polygon fork flow's scenarios")
    parser.add_argument(
        "--scratch-folder", type=Path, default=Path(tempfile.gettempdir()) / "pay-7331-e2e" / "run_all_flows"
    )
    options = parser.parse_args()
    all_flows_run = AllFlowsRun(options.scratch_folder.resolve(), group_count=options.groups)
    sys.exit(uvloop.run(all_flows_run.run()))
