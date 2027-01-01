"""The command line every flow on the fork stack shares, and the log of a run."""

import argparse
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
import tempfile
import time

from pydantic import BaseModel
from stack.json_documents import JSONDocuments

# A run's scenarios by name (``scenario_...``), in the order they run. Each returns what the results file keeps of it.
type Scenarios = Mapping[str, Callable[[], Awaitable[dict[str, object]]]]


class FlowOptions(BaseModel):
    scratch_folder: Path
    keep_stack: bool
    scenario_names: list[str]


class FlowCommand:
    """``--scratch-folder``, ``--keep-stack`` and, unless the flow has one scenario only, ``--scenario``. A wrong
    option prints the usage and ends the process with exit code 2."""

    def __init__(self, *, flow_name: str, description: str, takes_scenario_names: bool = True) -> None:
        self.parser = argparse.ArgumentParser(description=description)
        self.parser.add_argument(
            "--scratch-folder", type=Path, default=Path(tempfile.gettempdir()) / "pay-7331-e2e" / flow_name
        )
        self.parser.add_argument("--keep-stack", action="store_true", help="leave the stack running for a look")
        self.parser.set_defaults(scenario=[])
        if takes_scenario_names:
            self.parser.add_argument(
                "--scenario", action="append", help="run only this scenario (its function name); repeatable"
            )

    def parse_options(self) -> FlowOptions:
        options = vars(self.parser.parse_args())
        return FlowOptions(
            scratch_folder=options["scratch_folder"].resolve(),
            keep_stack=options["keep_stack"],
            scenario_names=options["scenario"],
        )

    def select_scenarios(self, scenarios: Scenarios, *, scenario_names: list[str]) -> Scenarios:
        """The named scenarios in the flow's own order; all of them when none is named."""
        if unknown_names := set(scenario_names) - set(scenarios):
            self.parser.error(f"no such scenario: {', '.join(sorted(unknown_names))}")
        return {name: scenario for name, scenario in scenarios.items() if not scenario_names or name in scenario_names}


class FlowLog:
    """Each step as one JSON line in the scratch folder's ``e2e_log.jsonl``, and shortened on the terminal."""

    def __init__(self, scratch_folder: Path) -> None:
        self.log_path = scratch_folder / "e2e_log.jsonl"
        self.documents = JSONDocuments()

    def write(self, step: str, **details: object) -> None:
        line = {"time": time.strftime("%H:%M:%S"), "step": step, **details}
        with self.log_path.open("a") as log_file:
            log_file.write(self.documents.format_line(line) + "\n")
        print(f"[{line['time']}] {step} {self.documents.format_line(details)[:300]}", flush=True)  # noqa: T201
