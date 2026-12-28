"""The Monero wallet's read types and what we ask of the scanner (PLAN.md section 14). Every port answers a
``MoneroSidecarFailureKind`` when the scanner is missing, does not answer or rejects the input. None of them logs a key
or a body."""

from datetime import datetime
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
