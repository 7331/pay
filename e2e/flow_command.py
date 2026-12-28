"""The command line every flow on the fork stack shares."""

import argparse
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
import tempfile

from pydantic import BaseModel

# A run's scenarios by name (``scenario_...``), in the order they run. Each returns what the results file keeps of it.
type Scenarios = Mapping[str, Callable[[], Awaitable[dict[str, object]]]]


class FlowOptions(BaseModel):
    scratch_folder: Path
    keep_stack: bool
    scenario_names: list[str]


class FlowCommand:
    """``--scratch-folder``, ``--keep-stack`` and, unless the flow has one scenario only, ``--scenario``. A refused
    option prints the usage and ends the process with exit code 2."""

    def __init__(self, *, flow_name: str, description: str, takes_scenario_names: bool = True) -> None:
        self.parser = argparse.ArgumentParser(description=description)
        self.parser.add_argument(
            "--scratch-folder", type=Path, default=Path(tempfile.gettempdir()) / "pay-7331-e2e" / flow_name
        )
        self.parser.add_argument("--keep-stack", action="store_true", help="leave the stack running for a look")
        if takes_scenario_names:
            self.parser.add_argument(
                "--scenario", action="append", default=[], help="run only this scenario (its function name); repeatable"
            )

    def parse_options(self) -> FlowOptions:
        options = vars(self.parser.parse_args())
        return FlowOptions(
            scratch_folder=options["scratch_folder"].resolve(),
            keep_stack=options["keep_stack"],
            scenario_names=options.get("scenario", []),
        )

    def select_scenarios(self, scenarios: Scenarios, *, scenario_names: list[str]) -> Scenarios:
        """The named scenarios in the flow's own order; all of them when none is named."""
        unknown_names = set(scenario_names) - set(scenarios)
        if unknown_names:
            self.parser.error(f"no such scenario: {', '.join(sorted(unknown_names))}")
        return {name: scenario for name, scenario in scenarios.items() if not scenario_names or name in scenario_names}
