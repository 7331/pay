"""The sidecar's answers, only the fields this client reads."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.infrastructure.monero_sidecar_api.enums import MoneroTransactionCheckOutcome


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
    """One chain of the scanner's ``GET /healthz``. ``confirmed_tip_height`` is the lower of
    our node's tip and another operator's, so one node's tip never makes money final. Both tips are null before the
    first completed tick, and the confirmed one also when no other operator answered."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    healthy_operator_count: int
    tip_height: int | None
    confirmed_tip_height: int | None
    scanned_height: int | None
    last_completed_tick_at: datetime | None
    unusable_wallet_count: int
    # Since when (Unix seconds) completed ticks have seen the confirmed tip more than 3 blocks under the tip, or none.
    confirmed_tip_lagging_since: datetime | None = None


class MoneroHealthResult(BaseModel):
    """``GET /healthz``: ``{"chains": [...]}``, one entry per chain the sidecar scans."""

    model_config = ConfigDict(frozen=True)

    chains: list[MoneroChainHealthEntry]


class MoneroChainHealth(MoneroChainHealthEntry):
    """A chain's entry once the scanner has completed a tick of it. While ``confirmed_tip_height`` is None nothing
    becomes final."""

    tip_height: int
    last_completed_tick_at: datetime


class MoneroTransactionCheck(BaseModel):
    """``POST /v1/transaction-checks`` ``{"chain_key", "txid", "invoice_id"}`` answers ``{"outcome",
    "amount_piconero", "confirmations"}``; the amount and confirmations are null where the outcome names none
    (``not_found``, ``failed``, ``other_address``), and confirmations are 0 for a pool transaction."""

    model_config = ConfigDict(frozen=True)

    outcome: MoneroTransactionCheckOutcome
    amount_piconero: int | None
    confirmations: int | None
