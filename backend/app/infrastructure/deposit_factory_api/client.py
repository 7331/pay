"""Calls the DepositForwarderFactory contract. The ABI is the contracts build's own
``contracts/abi/DepositForwarderFactory.json`` and the selectors come from it at import, so a changed signature fails
the start and not a sweep."""

from collections.abc import Sequence
from pathlib import Path

from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter

from app.infrastructure.deposit_factory_api.models import DepositSweptEvent
from app.infrastructure.evm_rpc_api.endpoint import ZERO_ADDRESS, EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import LogEntry

FACTORY_ABI_PATH = Path(__file__).resolve().parents[4] / "contracts" / "abi" / "DepositForwarderFactory.json"


class ABIEntry(BaseModel):
    """The parts of a forge ABI entry the signatures are built from."""

    model_config = ConfigDict(frozen=True)

    type: str
    name: str = ""
    inputs: list[dict[str, JsonValue]] = []


def read_abi_signature(entries: list[ABIEntry], *, name: str, entry_type: str) -> tuple[str, list[str]]:
    """``name(type,...)`` as selectors and topics hash it, and the input types alone."""
    for entry in entries:
        if entry.type == entry_type and entry.name == name:
            input_types = [str(argument["type"]) for argument in entry.inputs]
            return f"{name}({','.join(input_types)})", input_types
    raise RuntimeError(f"{FACTORY_ABI_PATH} has no {entry_type} {name}")


FACTORY_ABI_ENTRIES = TypeAdapter(list[ABIEntry]).validate_json(FACTORY_ABI_PATH.read_bytes())
PREDICT_SIGNATURE, PREDICT_INPUT_TYPES = read_abi_signature(
    FACTORY_ABI_ENTRIES, name="predictDepositAddress", entry_type="function"
)
SWEEP_SIGNATURE, SWEEP_INPUT_TYPES = read_abi_signature(
    FACTORY_ABI_ENTRIES, name="sweepToDestination", entry_type="function"
)
DEPOSIT_SWEPT_SIGNATURE, _ = read_abi_signature(FACTORY_ABI_ENTRIES, name="DepositSwept", entry_type="event")
PREDICT_SELECTOR = keccak(text=PREDICT_SIGNATURE)[:4]
SWEEP_SELECTOR = keccak(text=SWEEP_SIGNATURE)[:4]
DEPOSIT_SWEPT_TOPIC = "0x" + keccak(text=DEPOSIT_SWEPT_SIGNATURE).hex()


class DepositFactoryAPIClient:
    """One chain's factory. Calls go through the endpoint the caller's tick (or request) uses."""

    def __init__(self, factory_address: str) -> None:
        self.factory_address = to_checksum_address(factory_address)

    async def predict_deposit_address(
        self, endpoint: EVMRPCEndpoint, *, invoice_salt: bytes, destination_address: str
    ) -> str:
        """The factory's own ``predictDepositAddress`` (one eth_call), never a local copy of the init code."""
        call_data = PREDICT_SELECTOR + encode(PREDICT_INPUT_TYPES, [invoice_salt, destination_address])
        return_data = await endpoint.call_contract(self.factory_address, call_data=call_data)
        (predicted,) = decode(["address"], return_data)
        return to_checksum_address(predicted)

    def encode_sweep_call(
        self, *, invoice_salt: bytes, destination_address: str, token_addresses: Sequence[str]
    ) -> bytes:
        """Calldata of ``sweepToDestination``. Token contracts only, never address zero."""
        return SWEEP_SELECTOR + encode(SWEEP_INPUT_TYPES, [invoice_salt, destination_address, list(token_addresses)])

    def decode_deposit_swept(self, log_entry: LogEntry) -> DepositSweptEvent | None:
        """The event when ``log_entry`` is this factory's DepositSwept, else None."""
        if log_entry.address != self.factory_address or not log_entry.topics:
            return None
        if log_entry.topics[0] != DEPOSIT_SWEPT_TOPIC or len(log_entry.topics) != 4:
            return None
        token_address = self.read_address_from_topic(log_entry.topics[3])
        (amount,) = decode(["uint256"], bytes.fromhex(log_entry.data.removeprefix("0x")))
        return DepositSweptEvent(
            deposit_address=self.read_address_from_topic(log_entry.topics[1]),
            destination_address=self.read_address_from_topic(log_entry.topics[2]),
            token_address=None if token_address == ZERO_ADDRESS else token_address,
            amount=amount,
            block_number=log_entry.block_number,
            block_hash=log_entry.block_hash,
            transaction_hash=log_entry.transaction_hash,
            log_index=log_entry.log_index,
        )

    def read_address_from_topic(self, topic: str) -> str:
        return to_checksum_address("0x" + topic.removeprefix("0x")[-40:])

    async def read_deposit_swept_events(
        self, endpoint: EVMRPCEndpoint, *, from_block: int, to_block: int
    ) -> list[DepositSweptEvent] | None:
        """None when the range is too large for the endpoint."""
        log_entries = await endpoint.read_logs(
            addresses=[self.factory_address], topics=[DEPOSIT_SWEPT_TOPIC], from_block=from_block, to_block=to_block
        )
        return None if log_entries is None else self.list_deposit_swept(log_entries)

    async def read_deposit_swept_events_of_transactions(
        self, endpoint: EVMRPCEndpoint, *, transaction_hashes: Sequence[str]
    ) -> list[DepositSweptEvent]:
        """The same events from the transactions' receipts, which every node serves whatever its log limits."""
        receipts = await endpoint.read_transaction_receipts(transaction_hashes)
        return self.list_deposit_swept(
            [log_entry for receipt in receipts if receipt is not None for log_entry in receipt.logs]
        )

    def list_deposit_swept(self, log_entries: Sequence[LogEntry]) -> list[DepositSweptEvent]:
        """In chain order, each once."""
        events = {
            (event.block_number, event.log_index): event
            for log_entry in log_entries
            if (event := self.decode_deposit_swept(log_entry)) is not None
        }
        return [events[position] for position in sorted(events)]
