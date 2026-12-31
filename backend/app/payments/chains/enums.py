"""The closed sets of the chains domain."""

from enum import StrEnum


class ChainKind(StrEnum):
    """``evm``: an EVM chain with a chain id, deposit contracts and sweeps. ``monero``: the receiver's own Monero
    wallet, no chain id and no browser wallet."""

    EVM = "evm"
    MONERO = "monero"


class ChainStatus(StrEnum):
    """Whether payments on a network are noticed right now."""

    WORKING = "working"
    # The watcher has not read the network for a while: a payment made now counts once it reads again.
    DELAYED = "delayed"


class MoneroNetwork(StrEnum):
    """Explicit in every derivation and address: a stagenet address is never read as a mainnet one."""

    MAINNET = "mainnet"
    STAGENET = "stagenet"


class OperatorKeyRole(StrEnum):
    # PAY_OPERATOR_PRIVATE_KEY_<CHAIN>: refunds and their float, and sweeps when no sweeper key is set.
    REFUND = "refund"
    # PAY_SWEEPER_PRIVATE_KEYS_<CHAIN>: sweeps only, gas only.
    SWEEPER = "sweeper"


class ChainErrorCode(StrEnum):
    """Why a request about a chain or coin fails: the answer's ``detail``."""

    ASSET_NOT_SUPPORTED = "asset_not_supported"
    # The chain is of the other kind (EVM or Monero), or a Monero invoice has no account with a Monero wallet.
    CHAIN_KIND_NOT_SUPPORTED = "chain_kind_not_supported"
    CHAIN_NOT_ENABLED = "chain_not_enabled"
    # No listed coin has this CoinGecko id.
    COIN_LOGO_NOT_FOUND = "coin_logo_not_found"
    # The account turned this chain off in its own settings.
    CHAIN_TURNED_OFF = "chain_turned_off"
    # No deposit factory is configured on the chain yet.
    FACTORY_NOT_DEPLOYED = "factory_not_deployed"
    NO_ASSET_PICKED = "no_asset_picked"
