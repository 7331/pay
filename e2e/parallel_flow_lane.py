"""Flows that run one after another on their own stack, beside other lanes."""

import asyncio
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile

from command_runner import REPOSITORY_ROOT
from json_documents import JSONDocuments
from port_forwarder import PortForwarder
from pydantic import BaseModel


class LaneFlow(BaseModel):
    """One run of a flow script. ``scenario_names`` empty: all it has."""

    name: str
    script: str
    scenario_names: list[str] = []
    fork_chain: str = "polygon"


class ParallelFlowLane:
    """One lane's stack name, ports and flows. Each flow is a process of its own with its own scratch folder, where its
    log, results and terminal output (``stdout.log``) stay. ``in_quiet_network``: in a network of its own, which other
    lanes' containers do not disturb and which reaches nothing but the lane's stack (``quiet_network.py``)."""

    def __init__(
        self,
        number: int,
        *,
        flows: list[LaneFlow],
        scratch_folder: Path,
        shared_environment: dict[str, str],
        in_quiet_network: bool,
    ) -> None:
        self.flows = flows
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

    async def run(self) -> dict[str, dict[str, object]]:
        """Each flow's results by its name: what its ``e2e_results.json`` holds, and its exit code."""
        if not self.in_quiet_network:
            return {flow.name: await self.run_flow(flow, command_prefix=[]) for flow in self.flows}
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
                results = {flow.name: await self.run_flow(flow, command_prefix=command_prefix) for flow in self.flows}
                forwarding.cancel()
            return results

    async def run_flow(self, flow: LaneFlow, *, command_prefix: list[str]) -> dict[str, object]:
        flow_folder = self.scratch_folder / flow.name
        # An earlier run's.
        shutil.rmtree(flow_folder, ignore_errors=True)
        flow_folder.mkdir(parents=True)
        environment = {**self.environment, "PAY_E2E_FORK_CHAIN": flow.fork_chain}
        with (flow_folder / "stdout.log").open("w") as output_file:
            process = await asyncio.create_subprocess_exec(
                "env", *(f"{name}={value}" for name, value in environment.items()), *command_prefix,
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
        scenarios = (
            JSONDocuments().object_reader.validate_json(results_path.read_text()) if results_path.exists() else {}
        )
        return {"exit_code": exit_code, "scenarios": scenarios}
