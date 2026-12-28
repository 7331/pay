"""The log of a run on the fork stack."""

from pathlib import Path
import time

from json_documents import JSONDocuments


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
