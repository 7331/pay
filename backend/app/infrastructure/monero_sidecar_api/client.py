"""The xmr-scanner sidecar's HTTP API (PLAN.md section 14; ``xmr-scanner/README.md`` is the contract):

- ``POST /v1/wallet-checks`` ``{"network", "primary_address", "private_view_key"}`` -> ``{"address_valid",
  "view_key_matches"}``
- ``POST /v1/subaddresses`` the same plus ``"major_index"``, ``"minor_index"`` -> ``{"subaddress"}``
- ``GET /healthz`` -> ``{"ok", "chains": [{"chain_key", "ok", "node_count", "healthy_operator_count", "tip_height",
  "confirmed_tip_height", "scanned_height", "last_completed_tick_at", "unusable_wallet_count"}]}``
- ``POST /v1/transaction-checks`` ``{"chain_key", "txid", "invoice_id"}`` -> ``{"outcome", "amount_piconero",
  "confirmations"}``

Each of them answers 400 ``{"error"}`` on input it cannot parse. Short timeouts (5 s) for the key routes and the health
read: a wallet check runs inside a request that holds the account's row. A transaction check asks up to two node
operators, so it gets ``TRANSACTION_CHECK_TIMEOUT``. Request and response bodies are never logged and never put in an
exception (they carry a private view key); a failure logs its route and kind and is answered as its
``MoneroSidecarFailureKind``, never raised.
"""

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.infrastructure.monero_sidecar_api import models
from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import (
    MoneroChainHealth,
    MoneroHealthResult,
    MoneroSubaddressResult,
    MoneroTransactionCheck,
    MoneroWalletCheckResult,
)
from app.shared.logging import EventLogger

logger = EventLogger(__name__)

SIDECAR_REQUEST_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
# The sidecar bounds its own check at 20 s (``xmr-scanner/src/transaction_checks.rs``); this leaves it room to answer.
TRANSACTION_CHECK_TIMEOUT = httpx.Timeout(25.0, connect=2.0)
HEALTH_ROUTE = "/healthz"
WALLET_CHECKS_ROUTE = "/v1/wallet-checks"
SUBADDRESSES_ROUTE = "/v1/subaddresses"
TRANSACTION_CHECKS_ROUTE = "/v1/transaction-checks"
HTTP_STATUS_BAD_REQUEST = 400


class MoneroSidecarApiClient:
    """The xmr-scanner sidecar's HTTP API (PLAN.md section 14): Monero address and view key checks, subaddress
    derivation, the scanner's chain health and txid checks, done in Rust on monero-oxide, never in Python. Fills every
    Monero port of ``app.payments.monero_wallets.models`` (``MoneroSidecar``)."""

    def __init__(self, *, http_client: httpx.AsyncClient, base_url: str) -> None:
        self.http_client = http_client
        self.base_url = base_url.rstrip("/")

    def report_sidecar_failure(
        self, failure_kind: MoneroSidecarFailureKind, *, route: str, http_status: int | None = None
    ) -> MoneroSidecarFailureKind:
        """Logs the failure (route and kind only) and returns its kind."""
        logger.emit(
            models.MoneroSidecarRequestFailed(route=route, failure_kind=failure_kind.value, http_status=http_status),
        )
        return failure_kind

    async def request_sidecar[ResultModel: BaseModel](
        self,
        route: str,
        *,
        method: str,
        result_model: type[ResultModel],
        json_body: dict[str, str | int] | None = None,
        request_timeout: httpx.Timeout = SIDECAR_REQUEST_TIMEOUT,
    ) -> ResultModel | MoneroSidecarFailureKind:
        """The parsed answer, or why there is none: ``input_refused`` on a 400, which is not logged."""
        try:
            response = await self.http_client.request(
                method, f"{self.base_url}{route}", json=json_body, timeout=request_timeout
            )
        except httpx.HTTPError:
            return self.report_sidecar_failure(MoneroSidecarFailureKind.UNREACHABLE, route=route)
        if response.status_code == HTTP_STATUS_BAD_REQUEST:
            return MoneroSidecarFailureKind.INPUT_REFUSED
        if not response.is_success:
            return self.report_sidecar_failure(
                MoneroSidecarFailureKind.HTTP_STATUS, route=route, http_status=response.status_code
            )
        try:
            return result_model.model_validate_json(response.content)
        except ValidationError:
            return self.report_sidecar_failure(MoneroSidecarFailureKind.UNREADABLE, route=route)

    async def check_wallet(
        self, primary_address: str, *, private_view_key: SecretStr, network: str
    ) -> MoneroWalletCheckResult | MoneroSidecarFailureKind:
        return await self.request_sidecar(
            WALLET_CHECKS_ROUTE,
            method="POST",
            result_model=MoneroWalletCheckResult,
            json_body={
                "network": network,
                "primary_address": primary_address,
                "private_view_key": private_view_key.get_secret_value(),
            },
        )

    async def derive_subaddress(
        self,
        primary_address: str,
        *,
        private_view_key: SecretStr,
        network: str,
        major_index: int,
        minor_index: int,
    ) -> MoneroSubaddressResult | MoneroSidecarFailureKind:
        return await self.request_sidecar(
            SUBADDRESSES_ROUTE,
            method="POST",
            result_model=MoneroSubaddressResult,
            json_body={
                "network": network,
                "primary_address": primary_address,
                "private_view_key": private_view_key.get_secret_value(),
                "major_index": major_index,
                "minor_index": minor_index,
            },
        )

    async def read_chain_health(self, chain_key: str) -> MoneroChainHealth | MoneroSidecarFailureKind:
        """The chain's entry of ``/healthz``; ``chain_not_followed`` when the sidecar does not scan the chain or has not
        completed a tick of it yet. Whether the scan is stale is the caller's call (``monero_scanner_health.py``)."""
        match await self.request_sidecar(HEALTH_ROUTE, method="GET", result_model=MoneroHealthResult):
            case MoneroSidecarFailureKind() as failure_kind:
                return failure_kind
            case MoneroHealthResult(chains=chain_entries):
                pass
        for chain_entry in chain_entries:
            if (
                chain_entry.chain_key == chain_key
                and chain_entry.tip_height is not None
                and chain_entry.last_completed_tick_at is not None
            ):
                return MoneroChainHealth(
                    chain_key=chain_key,
                    tip_height=chain_entry.tip_height,
                    confirmed_tip_height=chain_entry.confirmed_tip_height,
                    scanned_height=chain_entry.scanned_height,
                    last_completed_tick_at=chain_entry.last_completed_tick_at,
                    unusable_wallet_count=chain_entry.unusable_wallet_count,
                    healthy_operator_count=chain_entry.healthy_operator_count,
                    confirmed_tip_lagging_since=chain_entry.confirmed_tip_lagging_since,
                )
        return self.report_sidecar_failure(MoneroSidecarFailureKind.CHAIN_NOT_FOLLOWED, route=HEALTH_ROUTE)

    async def check_transaction(
        self, chain_key: str, *, txid: str, invoice_id: str
    ) -> MoneroTransactionCheck | MoneroSidecarFailureKind:
        return await self.request_sidecar(
            TRANSACTION_CHECKS_ROUTE,
            method="POST",
            result_model=MoneroTransactionCheck,
            json_body={"chain_key": chain_key, "txid": txid, "invoice_id": invoice_id},
            request_timeout=TRANSACTION_CHECK_TIMEOUT,
        )
