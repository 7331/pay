"""The factory's DepositSwept event, decoded, and the parts of its ABI file that are read."""

from pydantic import BaseModel, ConfigDict, JsonValue


class DepositSweptEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    deposit_address: str
    destination_address: str
    # None for the native coin (the event's token is address zero).
    token_address: str | None
    amount: int
    block_number: int
    block_hash: str
    transaction_hash: str
    log_index: int


class ABIEntry(BaseModel):
    """The parts of a forge ABI entry the signatures are built from."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    type: str
    name: str = ""
    inputs: list[dict[str, JsonValue]] = []


class ABIArtifact(BaseModel):
    """A full forge artifact, as far as it is read."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    abi: list[ABIEntry]
