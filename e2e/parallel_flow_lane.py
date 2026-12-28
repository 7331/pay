"""Flows that run one after another on their own stack, beside other lanes."""

import asyncio
from pathlib import Path
import shutil
import signal
import sys

from command_runner import REPOSITORY_ROOT
from json_documents import JsonDocuments
from pydantic import BaseModel


class LaneFlow(BaseModel):
    """One run of a flow script. ``scenario_names`` empty: all it has."""

    name: str
    script: str
    scenario_names: list[str] = []
    fork_chain: str = "polygon"


class ParallelFlowLane:
    """One lane's stack name, ports and flows. Each flow is a process of its own with its own scratch folder, where its
    log, results and terminal output (``stdout.log``) stay."""

    def __init__(
        self, number: int, *, flows: list[LaneFlow], scratch_folder: Path, shared_environment: dict[str, str]
    ) -> None:
        self.flows = flows
        self.scratch_folder = scratch_folder
        self.environment = {
            **shared_environment,
            "PAY_E2E_STACK_NAME": f"e2e-lane-{number}",
            "PAY_E2E_API_PORT": str(18100 + number),
            "PAY_E2E_ANVIL_PORT": str(18600 + 2 * number),
            "PAY_E2E_ANVIL_ARBITRUM_PORT": str(18601 + 2 * number),
        }

    async def run(self) -> dict[str, dict[str, object]]:
        """Each flow's results by its name: what its ``e2e_results.json`` holds, and its exit code."""
        return {flow.name: await self.run_flow(flow) for flow in self.flows}

    async def run_flow(self, flow: LaneFlow) -> dict[str, object]:
        flow_folder = self.scratch_folder / flow.name
        # An earlier run's.
        shutil.rmtree(flow_folder, ignore_errors=True)
        flow_folder.mkdir(parents=True)
        environment = {**self.environment, "PAY_E2E_FORK_CHAIN": flow.fork_chain}
        with (flow_folder / "stdout.log").open("w") as output_file:
            process = await asyncio.create_subprocess_exec(
                "env", *(f"{name}={value}" for name, value in environment.items()),
                sys.executable, f"e2e/{flow.script}", "--scratch-folder", str(flow_folder),
                *(argument for name in flow.scenario_names for argument in ("--scenario", name)),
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
        scenarios = JsonDocuments().parse_object(results_path.read_text()) if results_path.exists() else {}
        return {"exit_code": exit_code, "scenarios": scenarios}
