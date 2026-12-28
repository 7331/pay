"""The contracts build's ABI of DepositForwarderFactory, read for its signatures."""

from pathlib import Path

from pydantic import TypeAdapter

from app.infrastructure.deposit_factory_api.models import AbiArtifact, AbiEntry

FACTORY_ABI_PATH = Path(__file__).resolve().parents[4] / "contracts" / "abi" / "DepositForwarderFactory.json"
# `forge inspect ... abi --json` writes the array; a full artifact nests it under "abi".
FACTORY_ABI_ADAPTER = TypeAdapter(list[AbiEntry] | AbiArtifact)


class FactoryAbi:
    """The factory's ABI entries, read from ``FACTORY_ABI_PATH``."""

    def __init__(self) -> None:
        match FACTORY_ABI_ADAPTER.validate_json(FACTORY_ABI_PATH.read_bytes()):
            case AbiArtifact() as artifact:
                self.entries = artifact.abi
            case entries:
                self.entries = entries

    def signature_of(self, name: str, *, entry_type: str) -> tuple[str, list[str]]:
        """``name(type,...)`` as selectors and topics hash it, and the input types alone."""
        for entry in self.entries:
            if entry.type == entry_type and entry.name == name:
                input_types = [str(argument["type"]) for argument in entry.inputs]
                return f"{name}({','.join(input_types)})", input_types
        raise RuntimeError(f"{FACTORY_ABI_PATH} has no {entry_type} {name}")
