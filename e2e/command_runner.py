"""The host's commands an e2e run uses (docker, forge)."""

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class CommandOutcome(BaseModel):
    exit_code: int
    output: str
    error_output: str


class CommandRunner:
    """Runs commands from the repository's root. A command gets this process's whole environment, and the variables of
    ``added_environment`` on top (through ``env``). One that is interrupted is killed, not left behind."""

    def __init__(self, commands_log_path: Path) -> None:
        self.commands_log_path = commands_log_path

    async def run(self, arguments: Sequence[str], *, added_environment: Mapping[str, str] | None = None) -> str:
        """Run a command, appending its error output to the commands log; raise on a non-zero exit."""
        outcome = await self.run_for_outcome(arguments, added_environment=added_environment)
        self.log_command(arguments, error_output=outcome.error_output)
        if outcome.exit_code != 0:
            raise AssertionError(
                f"{arguments[0]} {arguments[1]} failed with {outcome.exit_code}; see {self.commands_log_path}"
            )
        return outcome.output

    async def run_for_outcome(
        self,
        arguments: Sequence[str],
        *,
        added_environment: Mapping[str, str] | None = None,
        input_text: str | None = None,
    ) -> CommandOutcome:
        """Run a command whose exit code is the caller's to judge."""
        process = await asyncio.create_subprocess_exec(
            *self.build_command_line(arguments, added_environment=added_environment),
            cwd=REPOSITORY_ROOT,
            stdin=None if input_text is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            output, error_output = await process.communicate(None if input_text is None else input_text.encode())
        finally:
            await self.end_process(process)
        return CommandOutcome(
            exit_code=await process.wait(), output=output.decode(), error_output=error_output.decode()
        )

    async def run_into_file(
        self, arguments: Sequence[str], *, output_path: Path, added_environment: Mapping[str, str] | None = None
    ) -> None:
        """Run a command, whatever its exit code, with both its outputs in one file in the order they came."""
        with self.open_output_file(output_path) as output_file:
            process = await asyncio.create_subprocess_exec(
                *self.build_command_line(arguments, added_environment=added_environment),
                cwd=REPOSITORY_ROOT,
                stdout=output_file,
                stderr=output_file,
            )
            try:
                await process.wait()
            finally:
                await self.end_process(process)

    def build_command_line(self, arguments: Sequence[str], *, added_environment: Mapping[str, str] | None) -> list[str]:
        if not added_environment:
            return list(arguments)
        return ["env", *(f"{name}={value}" for name, value in added_environment.items()), *arguments]

    async def end_process(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            process.kill()
            await process.wait()

    def open_output_file(self, output_path: Path) -> TextIO:
        return output_path.open("w")

    def log_command(self, arguments: Sequence[str], *, error_output: str) -> None:
        with self.commands_log_path.open("a") as log_file:
            log_file.write(f"$ {' '.join(arguments[:6])} ...\n{error_output[-4000:]}\n")
