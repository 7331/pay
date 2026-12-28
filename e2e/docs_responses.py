"""The developer docs' example responses (frontend/src/pages/developer_docs/developer_docs_responses.json), captured
from an e2e run."""

from datetime import datetime
from pathlib import Path

from command_runner import REPOSITORY_ROOT
from docs_response_anonymizer import TIME_PATTERN, DocsResponseAnonymizer
from fork_stack import ForkStack
from json_documents import JSONDocuments

DOCS_RESPONSES_PATH = REPOSITORY_ROOT / "frontend/src/pages/developer_docs/developer_docs_responses.json"


class DocsResponses:
    """Compares a run's capture with the committed file, so the docs cannot drift from the API silently, or writes it
    there with ``PAY_E2E_WRITE_DOCS_RESPONSES=1``."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.documents = JSONDocuments()

    def write(self, captured: dict[str, object], *, order_ids: dict[str, str], capture_name: str = "merchant") -> Path:
        """Anonymises the capture, keeps it in the scratch folder, and compares its shape with the same keys of the
        committed file (or writes them into it with ``PAY_E2E_WRITE_DOCS_RESPONSES=1``). Each scenario that captures
        owns its own keys (merchant_operations_scenarios.py's, invoice_schedule_scenarios.py's), so either can run
        alone. ``order_ids`` maps this run's order ids to the ones the docs show."""
        anonymizer = DocsResponseAnonymizer(
            chains=self.stack.chains,
            public_base_url=self.stack.addresses.public_base_url,
            kept_addresses=self.list_token_addresses(),
            earliest_time=self.find_earliest_time(captured),
            order_ids=order_ids,
        )
        anonymized = self.documents.read_object(anonymizer.anonymize(captured))
        capture_path = self.stack.scratch_folder / f"developer_docs_responses_{capture_name}.json"
        capture_path.write_text(self.format_responses(anonymized))
        committed_responses = (
            self.documents.object_reader.validate_json(DOCS_RESPONSES_PATH.read_text())
            if DOCS_RESPONSES_PATH.exists()
            else {}
        )
        if self.stack.settings.write_docs_responses == "1":
            DOCS_RESPONSES_PATH.write_text(self.format_responses({**committed_responses, **anonymized}))
            return DOCS_RESPONSES_PATH
        committed = {key: committed_responses[key] for key in anonymized if key in committed_responses}
        missing_paths = sorted(self.describe_shape(anonymized) - self.describe_shape(committed))
        stale_paths = sorted(self.describe_shape(committed) - self.describe_shape(anonymized))
        self.stack.checks.require(
            not missing_paths and not stale_paths,
            message=f"the docs' example responses drifted from the API (new {missing_paths[:8]}, "
            f"gone {stale_paths[:8]}); rerun with PAY_E2E_WRITE_DOCS_RESPONSES=1 or copy {capture_path}",
        )
        return capture_path

    def format_responses(self, responses: dict[str, object]) -> str:
        return self.documents.format_indented(responses, ensure_ascii=False) + "\n"

    def list_token_addresses(self) -> set[str]:
        return {
            asset["token_address"]
            for table in self.stack.chains.tables.values()
            for asset in table.get("assets", [])
            if asset.get("token_address")
        }

    def find_earliest_time(self, value: object) -> datetime:
        times = [datetime.fromisoformat(found) for found in TIME_PATTERN.findall(self.documents.format_line(value))]
        return min(times)

    def describe_shape(self, value: object, *, path: str = "$") -> set[str]:
        """Every key path with its JSON type; list items merged, so the shape does not depend on how many there are."""
        match value:
            case dict():
                return {f"{path}:object"} | {
                    shape for key, item in value.items() for shape in self.describe_shape(item, path=f"{path}.{key}")
                }
            case list():
                return {f"{path}:array"} | {
                    shape for item in value for shape in self.describe_shape(item, path=f"{path}[]")
                }
            case None:
                return {f"{path}:null"}
            case bool():
                return {f"{path}:boolean"}
            case int() | float():
                return {f"{path}:number"}
            case _:
                return {f"{path}:string"}
