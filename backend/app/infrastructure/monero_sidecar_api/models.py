"""The sidecar's answers, only the fields this client reads."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class MoneroWalletCheckResult(BaseModel):
    """``POST /v1/wallet-checks``: the address's checksum, length and network prefix, and ``a*G == A`` of the private
    view key against the public view key inside the address."""

    model_config = ConfigDict(frozen=True)

    address_valid: bool
    view_key_matches: bool


class MoneroSubaddressResult(BaseModel):
    """``POST /v1/subaddresses``."""

    model_config = ConfigDict(frozen=True)

    subaddress: str


class MoneroChainHealthEntry(BaseModel):
    """One chain of the scanner's ``GET /healthz`` (``xmr-scanner/README.md``). ``confirmed_tip_height`` is the lower of
    our node's tip and another operator's, so one node's tip never makes money final. Both tips are null before the
    first completed tick, and the confirmed one also when no other operator answered."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    ok: bool
    node_count: int
    healthy_operator_count: int
    tip_height: int | None
    confirmed_tip_height: int | None
    scanned_height: int | None
    last_completed_tick_at: datetime | None
    unusable_wallet_count: int
    # Since when (Unix seconds) completed ticks have seen the confirmed tip more than 3 blocks under the tip, or none.
    confirmed_tip_lagging_since: datetime | None = None


class MoneroHealthResult(BaseModel):
    """``GET /healthz``: ``{"ok", "chains": [...]}``, one entry per chain the sidecar scans."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    chains: list[MoneroChainHealthEntry]


class MoneroChainHealth(BaseModel):
    """The sidecar's ``GET /healthz`` for one chain, once it has completed a tick: the tip it follows, the confirmed
    tip final counting reads (``None`` while no second operator answered: nothing becomes final), how far its scan
    got, when its last tick completed, how many watched wallets it cannot scan and since when the confirmed tip has
    lagged the tip (``None`` while it keeps up)."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    tip_height: int
    confirmed_tip_height: int | None
    scanned_height: int | None
    last_completed_tick_at: datetime
    unusable_wallet_count: int
    healthy_operator_count: int
    confirmed_tip_lagging_since: datetime | None = None


class MoneroTransactionCheckOutcome(StrEnum):
    """What the scanner found of a transaction the payer pasted. ``confirming`` pays this invoice but is not recorded in
    a block yet, and ``other_address`` pays someone else. ``failed`` means proven bad (a double spend, or two node
    operators disagree), while ``unavailable`` means nothing was proven and the payer can try again."""

    COUNTED = "counted"
    CONFIRMING = "confirming"
    OTHER_ADDRESS = "other_address"
    NOT_FOUND = "not_found"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class MoneroTransactionCheck(BaseModel):
    """``POST /v1/transaction-checks`` ``{"chain_key", "txid", "invoice_id"}`` answers ``{"outcome",
    "amount_piconero", "confirmations"}``; the amount and confirmations are null where the outcome names none
    (``not_found``, ``failed``, ``other_address``), and confirmations are 0 for a pool transaction."""

    model_config = ConfigDict(frozen=True)

    outcome: MoneroTransactionCheckOutcome
    amount_piconero: int | None
    confirmations: int | None
