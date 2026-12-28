"""The Monero wallet's read types. None of them holds a key."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.payments.chains.enums import MoneroNetwork


class MoneroWalletValue(BaseModel):
    """An active wallet as the invoice flow reads it. Carries no key: ``MoneroWalletService`` opens the view key only
    for the one call that needs it."""

    model_config = ConfigDict(frozen=True)

    id: int
    account_id: int
    chain_key: str
    # The receiver's primary address (public): shown back in settings, an XMR invoice's destination and a Monero
    # quantity link's. The view key is never in this value.
    primary_address: str
    network: MoneroNetwork
    major_index: int
    next_minor_index: int
    confirmed_lookahead_minor_count: int
    created_at: datetime


class MoneroSubaddressAllocation(BaseModel):
    """The minor a new XMR invoice takes, with the wallet it belongs to."""

    model_config = ConfigDict(frozen=True)

    monero_wallet_id: int
    # The wallet's primary address: the invoice's destination.
    primary_address: str
    subaddress_minor: int
    # True when the gap has reached the warning: the caller raises it in `/activity`'s Needs you.
    lookahead_warning: bool
