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


class ChainErrorCode(StrEnum):
    """Why a request about a chain or coin fails: the answer's ``detail``."""

    ASSET_NOT_SUPPORTED = "asset_not_supported"
    # The chain is of the other kind (EVM or Monero), or a Monero invoice has no account with a Monero wallet.
    CHAIN_KIND_NOT_SUPPORTED = "chain_kind_not_supported"
    CHAIN_NOT_ENABLED = "chain_not_enabled"
    # No deposit factory is configured on the chain yet.
    FACTORY_NOT_DEPLOYED = "factory_not_deployed"
    NO_ASSET_PICKED = "no_asset_picked"
