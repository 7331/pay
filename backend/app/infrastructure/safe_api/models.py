"""What the Safe and Allowance Module encoders take and the readers return."""

from pydantic import BaseModel, ConfigDict


class SafeCall(BaseModel):
    """One call a Safe makes, with no value (a Transaction Builder entry, one leg of a MultiSendCallOnly batch)."""

    model_config = ConfigDict(frozen=True)

    to: str
    data: bytes
    # What it does, for the operator's eyes (the batch's printout); not encoded.
    description: str


class TokenAllowance(BaseModel):
    """``getTokenAllowance``'s ``[amount, spent, resetTimeMin, lastResetMin, nonce]``, base units and minutes."""

    model_config = ConfigDict(frozen=True)

    amount: int
    spent: int
    reset_time_minutes: int
    last_reset_minute: int
    nonce: int
