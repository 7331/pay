"""The developer docs' example responses (frontend/src/pages/developer_docs/developer_docs_responses.json), captured
from an e2e run."""

from datetime import UTC, datetime
from pathlib import Path
import re

from stack.command_runner import REPOSITORY_ROOT
from stack.flow_checks import require
from stack.fork_chains import ForkChains
from stack.fork_stack import ForkStack
from stack.json_documents import JSONDocuments


class DocsResponseAnonymizer:
    """Replaces what only this run has with stable stand-ins, the same value for the same original everywhere: the
    fork's chain becomes ``polygon`` as production names it, the stack's URL ``https://pay.7331.org``, every address
    but the chains' token addresses a ``0x`` pattern, every hash, id and order id a fixed one, times shifted so the
    earliest is 2026-10-20 12:00 UTC (whole seconds)."""

    def __init__(
        self,
        captured: dict[str, object],
        *,
        chains: ForkChains,
        public_base_url: str,
        kept_addresses: set[str],
        order_ids: dict[str, str],
        time_pattern: re.Pattern[str] = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z"),
    ) -> None:
        self.chain_key = chains.primary.chain_key
        self.polygon_table = chains.tables["polygon"]
        self.public_base_url = public_base_url
        self.kept_addresses = {address.lower() for address in kept_addresses}
        self.time_pattern = time_pattern
        self.earliest_time = min(
            datetime.fromisoformat(found) for found in time_pattern.findall(JSONDocuments().format_line(captured))
        )
        self.order_ids = order_ids
        self.replacements_by_kind: dict[str, dict[str, str]] = {"address": {}, "hash": {}, "public_id": {}}

    def stand_in(self, original: str, *, kind: str) -> str:
        """The n-th distinct value of a kind: ``0x0101...`` for the first address or hash, a base58 run for an id."""
        replacements = self.replacements_by_kind[kind]
        if original.lower() not in replacements:
            index = len(replacements) + 1
            if kind == "address":
                replacement = "0x" + f"{index:02x}" * 20
            elif kind == "hash":
                replacement = "0x" + f"{index:02x}" * 32
            else:
                prefix = original.split("_", 1)[0]
                alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
                replacement = f"{prefix}_" + "".join(alphabet[(index * 7 + step) % 58] for step in range(22))
            replacements[original.lower()] = replacement
        return replacements[original.lower()]

    def shift_time(self, match: re.Match[str]) -> str:
        moment = datetime.fromisoformat(match.group(0))
        shifted = datetime(2026, 10, 20, 12, 0, tzinfo=UTC) + (moment - self.earliest_time)
        return shifted.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    def anonymize_text(
        self,
        text: str,
        *,
        address_pattern: re.Pattern[str] = re.compile(r"0x[0-9a-fA-F]{40}(?![0-9a-fA-F])"),
        hash_pattern: re.Pattern[str] = re.compile(r"0x[0-9a-fA-F]{64}(?![0-9a-fA-F])"),
        # Every random public id, and a test delivery's webhook-id, which is as random.
        public_id_pattern: re.Pattern[str] = re.compile(
            r"\b(?:inv|lnk|sda|sdp|sch|evt|whd|tok|pk|test)_[1-9A-HJ-NP-Za-km-z]{22}\b"
        ),
    ) -> str:
        text = text.replace(self.public_base_url, "https://pay.7331.org")
        for original, replacement in self.order_ids.items():
            text = text.replace(original, replacement)
        text = hash_pattern.sub(lambda match: self.stand_in(match.group(0), kind="hash"), text)
        text = address_pattern.sub(
            lambda match: (
                match.group(0)
                if match.group(0).lower() in self.kept_addresses
                else self.stand_in(match.group(0), kind="address")
            ),
            text,
        )
        text = public_id_pattern.sub(
            lambda match: (
                match.group(0)
                if match.group(0).startswith(("inv_Test", "sda_Test", "sdp_Test", "sch_Test"))
                else self.stand_in(match.group(0), kind="public_id")
            ),
            text,
        )
        return self.time_pattern.sub(self.shift_time, text)

    def anonymize(self, value: object) -> object:
        match value:
            case dict():
                anonymized = {key: self.anonymize(item) for key, item in value.items()}
                if anonymized.get("id") == self.chain_key and "evm_chain_id" in anonymized:
                    anonymized.update(id="polygon", name=self.polygon_table["name"],
                                      expected_finality_seconds=self.polygon_table["expected_finality_seconds"])  # fmt: skip
                if anonymized.get("chain_id") == self.chain_key:
                    anonymized["chain_id"] = "polygon"
                # An invoice schedule's offered chains.
                match anonymized.get("accepted_assets"):
                    case dict() as accepted_assets:
                        anonymized["accepted_assets"] = {
                            "polygon" if chain_id == self.chain_key else chain_id: asset_symbols
                            for chain_id, asset_symbols in accepted_assets.items()
                        }
                return anonymized
            case list():
                return [self.anonymize(item) for item in value]
            case str():
                return self.anonymize_text(value).replace(f",{self.chain_key},", ",polygon,")
            case _:
                return value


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
            captured,
            chains=self.stack.chains,
            public_base_url=self.stack.addresses.public_base_url,
            kept_addresses=self.list_token_addresses(),
            order_ids=order_ids,
        )
        anonymized = self.documents.read_object(anonymizer.anonymize(captured))
        capture_path = self.stack.scratch_folder / f"developer_docs_responses_{capture_name}.json"
        capture_path.write_text(self.format_responses(anonymized))
        docs_responses_path = REPOSITORY_ROOT / "frontend/src/pages/developer_docs/developer_docs_responses.json"
        committed_responses = (
            self.documents.object_reader.validate_json(docs_responses_path.read_text())
            if docs_responses_path.exists()
            else {}
        )
        if self.stack.settings.write_docs_responses:
            docs_responses_path.write_text(self.format_responses({**committed_responses, **anonymized}))
            return docs_responses_path
        committed = {key: committed_responses[key] for key in anonymized if key in committed_responses}
        missing_paths = sorted(self.describe_shape(anonymized) - self.describe_shape(committed))
        stale_paths = sorted(self.describe_shape(committed) - self.describe_shape(anonymized))
        require(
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
            for asset in table["assets"]
            if asset.get("token_address")
        }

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
