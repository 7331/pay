"""What a live run prints: it writes nothing to disk."""

import sys
import time

from json_documents import JsonDocuments
from pydantic_core import PydanticSerializationError


class LiveFlowLog:
    """Each step as one JSON line on stdout; a refusal to start on stderr."""

    def __init__(self, *, shows_time: bool) -> None:
        self.shows_time = shows_time
        self.documents = JsonDocuments()

    def write(self, step: str, **details: object) -> None:
        clock = {"time": time.strftime("%H:%M:%S")} if self.shows_time else {}
        try:
            line = self.documents.format_line({**clock, "step": step, **details})
        except PydanticSerializationError:
            # An answer quoted here can hold text that is not valid Unicode, and a log line must not stop a run between
            # a payment and what follows it.
            line = self.documents.format_line({**clock, "step": step, "details": ascii(details)})
        print(line, flush=True)  # noqa: T201

    def print_result(self, result: dict[str, object], *, is_indented: bool = True) -> None:
        text = self.documents.format_indented(result) if is_indented else self.documents.format_line(result)
        print(text, flush=True)  # noqa: T201

    def print_refusal(self, message: str) -> None:
        print(message, file=sys.stderr)  # noqa: T201
