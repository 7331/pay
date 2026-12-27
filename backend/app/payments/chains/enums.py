"""The closed sets of the chains domain."""

from enum import StrEnum


class ChainKind(StrEnum):
    """``evm``: an EVM chain with a chain id, deposit contracts and sweeps. ``monero``: the receiver's own Monero
    wallet, no chain id and no browser wallet."""

    EVM = "evm"
    MONERO = "monero"


class MoneroNetwork(StrEnum):
    """Explicit in every derivation and address: a stagenet address is never read as a mainnet one."""

    MAINNET = "mainnet"
    STAGENET = "stagenet"


class TopUpRole(StrEnum):
    """The operator keys a top-up rule keeps funded."""

    # The refund key: float and refund gas.
    REFUND = "refund"
    # Each sweeper key: gas only.
    SWEEPER = "sweeper"
