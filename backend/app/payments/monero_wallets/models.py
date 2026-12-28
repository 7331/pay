"""Read types of the Monero wallet domain, and the ports the scanner sidecar fills in (PLAN.md section 14).

One client fills every port: ``app.infrastructure.monero_sidecar_api.client.MoneroSidecarApiClient`` when a Monero
chain is enabled and ``PAY_MONERO_SIDECAR_URL`` is set, else ``UnavailableMoneroSidecar``. Every port answers the
client's ``MoneroSidecarFailureKind`` when the sidecar is not set up, does not answer, answers nonsense or refuses the
input (a 400); callers turn it into a ``monero_sidecar_unavailable`` refusal (503) or a refusal of their own. No port logs a key
or a body.

Typed log records of the Monero wallet domain. Ids and counts only: never an address, a key or a username.
"""

from datetime import datetime
import logging
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, SecretStr

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import (
    MoneroChainHealth,
    MoneroSubaddressResult,
    MoneroTransactionCheck,
    MoneroWalletCheckResult,
)
from app.payments.chains.enums import MoneroNetwork
from app.shared.logging import LogEvent


class MoneroKeyChecks(Protocol):
    """The checks before a wallet is saved, in one call (``POST /v1/wallet-checks``). The crypto (Ed25519 and Base58
    with Monero's checksum) lives in the sidecar, not in Python."""

    async def check_wallet(
        self, primary_address: str, *, private_view_key: SecretStr, network: MoneroNetwork
    ) -> MoneroWalletCheckResult | MoneroSidecarFailureKind:
        """``address_valid``: checksum, 95 characters and the network's prefix (mainnet 4, stagenet 5).
        ``view_key_matches``: ``a*G == A`` against the public view key inside the address."""
        ...


class MoneroSubaddressDeriver(Protocol):
    """``POST /v1/subaddresses`` with ``{"network", "primary_address", "private_view_key": "<64 hex>", "major_index",
    "minor_index"}`` answers ``{"subaddress"}``. ``MoneroWalletService`` opens the view key for this one call only."""

    async def derive_subaddress(
        self,
        primary_address: str,
        *,
        private_view_key: SecretStr,
        network: MoneroNetwork,
        major_index: int,
        minor_index: int,
    ) -> MoneroSubaddressResult | MoneroSidecarFailureKind: ...


class MoneroScannerReader(Protocol):
    """What the watcher, ``reconcile`` and the payer's "I paid" ask the sidecar."""

    async def read_chain_health(self, chain_key: str) -> MoneroChainHealth | MoneroSidecarFailureKind:
        """``GET /healthz``: the chain's ``tip_height`` and its healthy operator count."""
        ...

    async def check_transaction(
        self, chain_key: str, *, txid: str, invoice_id: str
    ) -> MoneroTransactionCheck | MoneroSidecarFailureKind:
        """``POST /v1/transaction-checks``: the txid decoded with the invoice wallet's view key and cross-checked."""
        ...


class MoneroWalletSidecar(MoneroKeyChecks, MoneroSubaddressDeriver, Protocol):
    """What ``MoneroWalletService`` asks the sidecar: the wallet checks and the subaddress derivation."""


# Runtime checkable: ``InvoiceWiring`` (pydantic, arbitrary types) validates the field with ``isinstance``.
@runtime_checkable  # nosemgrep: runtime-checkable-needs-runtime-consumer
class MoneroSidecar(MoneroWalletSidecar, MoneroScannerReader, Protocol):
    """Every port, as the invoice wiring holds it."""


class UnavailableMoneroSidecar:
    """Stands in for the sidecar client while none is set up: every call answers
    ``not_configured``, so XMR invoices and wallet changes are ``monero_sidecar_unavailable`` and Monero ticks credit
    nothing."""

    async def check_wallet(
        self,
        primary_address: str,  # noqa: ARG002  # the protocol's signature
        *,
        private_view_key: SecretStr,  # noqa: ARG002  # the protocol's signature
        network: MoneroNetwork,  # noqa: ARG002  # the protocol's signature
    ) -> MoneroSidecarFailureKind:
        return MoneroSidecarFailureKind.NOT_CONFIGURED

    async def derive_subaddress(
        self,
        primary_address: str,  # noqa: ARG002  # the protocol's signature
        *,
        private_view_key: SecretStr,  # noqa: ARG002  # the protocol's signature
        network: MoneroNetwork,  # noqa: ARG002  # the protocol's signature
        major_index: int,  # noqa: ARG002  # the protocol's signature
        minor_index: int,  # noqa: ARG002  # the protocol's signature
    ) -> MoneroSidecarFailureKind:
        return MoneroSidecarFailureKind.NOT_CONFIGURED

    async def read_chain_health(
        self,
        chain_key: str,  # noqa: ARG002  # the protocol's signature
    ) -> MoneroSidecarFailureKind:
        return MoneroSidecarFailureKind.NOT_CONFIGURED

    async def check_transaction(
        self,
        chain_key: str,  # noqa: ARG002  # the protocol's signature
        *,
        txid: str,  # noqa: ARG002  # the protocol's signature
        invoice_id: str,  # noqa: ARG002  # the protocol's signature
    ) -> MoneroSidecarFailureKind:
        return MoneroSidecarFailureKind.NOT_CONFIGURED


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


class MoneroWalletSet(LogEvent):
    message = "Monero wallet set"
    operation = "monero_wallet"
    account_id: int
    chain_key: str
    wallet_id: int
    replaced_wallet_id: int | None
    # True when the account went back to an address it held before: its old row, with its minors, is active again.
    reactivated: bool


class MoneroSubaddressAllocated(LogEvent):
    message = "Monero subaddress minor allocated"
    operation = "monero_subaddress"
    wallet_id: int
    subaddress_minor: int


class MoneroSubaddressRefused(LogEvent):
    level = logging.ERROR
    message = "The Monero sidecar answered a subaddress of the wrong length or network; the invoice was refused"
    operation = "monero_subaddress"
    wallet_id: int


class MoneroLookaheadWarning(LogEvent):
    level = logging.WARNING
    message = "A Monero wallet's gap of subaddresses past its last received output reached the lookahead warning"
    operation = "monero_subaddress"
    wallet_id: int
    unreceived_minor_gap: int
    confirmed_lookahead_minor_count: int


class MoneroLookaheadRefused(LogEvent):
    level = logging.WARNING
    message = "A new Monero invoice was refused: the gap past the last received output reached the lookahead limit"
    operation = "monero_subaddress"
    wallet_id: int
    unreceived_minor_gap: int
    confirmed_lookahead_minor_count: int


class MoneroLookaheadConfirmed(LogEvent):
    message = "A receiver confirmed a wider Monero wallet lookahead"
    operation = "monero_subaddress"
    wallet_id: int
    confirmed_lookahead_minor_count: int
