"""The webhook receiver (e2e/webhook_receiver.py) on the e2e stack's network, for the scenarios that need an account's
own server."""

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path
import subprocess
import time

from command_runner import CommandRunner
from flow_log import FlowLog
from gateway_api import SCENARIO_TIMEOUT_SECONDS
from json_documents import JSONDocuments
from stack_addresses import StackAddresses


class WebhookReceiverContainer:
    """Starts and stops the receiver and reads what reached it. A record is one POST: ``path``, ``headers``, ``body`` as
    sent and ``answered_status``; ``discord`` is true on the ones sent to its Discord stand-in."""

    def __init__(self, addresses: StackAddresses, *, runner: CommandRunner, log: FlowLog) -> None:
        self.container_name = addresses.webhook_receiver_container
        self.network_name = f"{addresses.compose_project}_egress"
        self.image = addresses.backend_image
        self.path = "/hooks/pay?source=e2e"
        self.url = f"http://{self.container_name}:8080{self.path}"
        self.runner = runner
        self.log = log
        self.documents = JSONDocuments()

    async def start(self, *, receiver_environment: Mapping[str, str]) -> None:
        """In a container on the stack's egress network (the api's way out), configured by ``receiver_environment`` (the
        receiver's docstring names the variables)."""
        environment_arguments = [
            argument for name, value in receiver_environment.items() for argument in ("--env", f"{name}={value}")
        ]
        await self.runner.run([
            "docker", "run", "-d", "--rm", "--name", self.container_name, "--network", self.network_name,
            *environment_arguments,
            # As an argument, not a bind mount: the image's user cannot read a file owned by the host's user.
            "--entrypoint", "python", self.image, "-c", self.read_receiver_source(),
        ])  # fmt: skip

    async def stop(self) -> None:
        """Whether or not it runs."""
        await self.runner.run_for_outcome(["docker", "rm", "-f", self.container_name])

    def read_receiver_source(self) -> str:
        return (Path(__file__).resolve().parent / "webhook_receiver.py").read_text()

    async def read_records(self) -> list[dict[str, object]]:
        arguments = ["docker", "exec", self.container_name, "cat", "/tmp/webhook_received.jsonl"]  # noqa: S108
        outcome = await self.runner.run_for_outcome(arguments)
        if outcome.exit_code != 0:
            raise subprocess.CalledProcessError(outcome.exit_code, arguments, outcome.output, outcome.error_output)
        return [
            self.documents.object_reader.validate_json(line) for line in outcome.output.splitlines() if line.strip()
        ]

    def read_record_type(self, record: dict[str, object]) -> str:
        """The event type in the delivery's body, or ``discord``."""
        if record.get("discord"):
            return "discord"
        return str(self.read_body(record).get("type"))

    def read_body(self, record: dict[str, object]) -> dict[str, object]:
        return self.documents.object_reader.validate_json(str(record["body"]))

    def select_records(self, records: list[dict[str, object]], *, event_type: str) -> list[dict[str, object]]:
        return [record for record in records if self.read_record_type(record) == event_type]

    async def wait_for_records(
        self, *, description: str, condition: Callable[[list[dict[str, object]]], bool]
    ) -> list[dict[str, object]]:
        """Every record so far, once ``condition`` holds for them."""
        deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
        records = await self.read_records()
        while not condition(records):
            if time.monotonic() > deadline:
                received = [(self.read_record_type(record), record["answered_status"]) for record in records]
                self.log.write("timeout", waiting_for=description, received=received)
                raise AssertionError(f"webhook receiver: no {description} in {SCENARIO_TIMEOUT_SECONDS} s")
            await asyncio.sleep(1)
            records = await self.read_records()
        return records
