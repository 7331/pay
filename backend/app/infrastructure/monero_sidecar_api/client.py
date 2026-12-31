"""Talks to our Monero scanner; its routes are in ``xmr-scanner/src/http_api.rs``. Bodies carry a private view key, so
they are never logged and never put in an error: a failure comes back as a ``MoneroSidecarFailureKind``."""

import httpx
from pydantic import BaseModel, ConfigDict, Secret, ValidationError
from pydantic_core import to_json
import structlog

from app.infrastructure.monero_sidecar_api.enums import MoneroSidecarFailureKind
from app.infrastructure.monero_sidecar_api.models import (
    MoneroChainHealth,
    MoneroChainHealthEntry,
    MoneroTransactionCheck,
    MoneroWalletCheckResult,
)

logger = structlog.get_logger(__name__)

SIDECAR_REQUEST_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
# The sidecar bounds its own check at 20 s (``xmr-scanner/src/transaction_checks.rs``); this leaves it room to answer.
TRANSACTION_CHECK_TIMEOUT = httpx.Timeout(25.0, connect=2.0)
HEALTH_ROUTE = "/healthz"
WALLET_CHECKS_ROUTE = "/v1/wallet-checks"
SUBADDRESSES_ROUTE = "/v1/subaddresses"
TRANSACTION_CHECKS_ROUTE = "/v1/transaction-checks"
HTTP_STATUS_BAD_REQUEST = 400


class MoneroSubaddressResponse(BaseModel):
    """``POST /v1/subaddresses``."""

    model_config = ConfigDict(frozen=True)

    subaddress: str


class MoneroHealthResponse(BaseModel):
    """``GET /healthz``: ``{"chains": [...]}``, one entry per chain the sidecar scans."""

    model_config = ConfigDict(frozen=True)

    chains: list[MoneroChainHealthEntry]


class MoneroSidecarAPIClient:
    """The xmr-scanner sidecar's HTTP API: Monero address and view key checks, subaddress
    derivation, the scanner's chain health and transaction checks, done in Rust on monero-oxide, never in Python. With
    an empty ``base_url`` there is no sidecar, and every call answers ``not_configured``."""

    def __init__(self, *, http_client: httpx.AsyncClient, base_url: str) -> None:
        self.http_client = http_client
        self.base_url = base_url.rstrip("/")

    def report_sidecar_failure(
        self, failure_kind: MoneroSidecarFailureKind, *, route: str, http_status: int | None = None
    ) -> MoneroSidecarFailureKind:
        """Logs the failure (route and kind only) and returns its kind."""
        logger.warning(
            "A Monero sidecar request failed", route=route, failure_kind=failure_kind.value, http_status=http_status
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
        """The parsed answer, or why there is none. ``not_configured`` and ``input_invalid`` (a 400) are not logged."""
        if not self.base_url:
            return MoneroSidecarFailureKind.NOT_CONFIGURED
        content = to_json(json_body) if json_body is not None else None
        headers = {"Content-Type": "application/json"} if content is not None else None
        try:
            response = await self.http_client.request(
                method, f"{self.base_url}{route}", content=content, headers=headers, timeout=request_timeout
            )
        except httpx.HTTPError:
            return self.report_sidecar_failure(MoneroSidecarFailureKind.UNREACHABLE, route=route)
        if response.status_code == HTTP_STATUS_BAD_REQUEST:
            return MoneroSidecarFailureKind.INPUT_INVALID
        if not response.is_success:
            return self.report_sidecar_failure(
                MoneroSidecarFailureKind.HTTP_STATUS, route=route, http_status=response.status_code
            )
        try:
            return result_model.model_validate_json(response.content)
        except ValidationError:
            return self.report_sidecar_failure(MoneroSidecarFailureKind.UNREADABLE, route=route)

    async def check_wallet(
        self, primary_address: str, *, private_view_key: Secret[str], network: str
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
        private_view_key: Secret[str],
        network: str,
        major_index: int,
        minor_index: int,
    ) -> str | MoneroSidecarFailureKind:
        match await self.request_sidecar(
            SUBADDRESSES_ROUTE,
            method="POST",
            result_model=MoneroSubaddressResponse,
            json_body={
                "network": network,
                "primary_address": primary_address,
                "private_view_key": private_view_key.get_secret_value(),
                "major_index": major_index,
                "minor_index": minor_index,
            },
        ):
            case MoneroSidecarFailureKind() as failure_kind:
                return failure_kind
            case MoneroSubaddressResponse(subaddress=subaddress):
                return subaddress

    async def read_chain_health(self, chain_key: str) -> MoneroChainHealth | MoneroSidecarFailureKind:
        """The chain's entry of ``/healthz``; ``chain_not_followed`` when the sidecar does not scan the chain or has not
        completed a tick of it yet. Whether the scan is stale is the caller's call (``monero_scanner_health.py``)."""
        match await self.request_sidecar(HEALTH_ROUTE, method="GET", result_model=MoneroHealthResponse):
            case MoneroSidecarFailureKind() as failure_kind:
                return failure_kind
            case MoneroHealthResponse(chains=chain_entries):
                pass
        for chain_entry in chain_entries:
            if (
                chain_entry.chain_key == chain_key
                and chain_entry.tip_height is not None
                and chain_entry.last_completed_tick_at is not None
            ):
                return MoneroChainHealth(
                    chain_key=chain_entry.chain_key,
                    healthy_operator_count=chain_entry.healthy_operator_count,
                    trusted_node_is_healthy=chain_entry.trusted_node_is_healthy,
                    tip_height=chain_entry.tip_height,
                    confirmed_tip_height=chain_entry.confirmed_tip_height,
                    scanned_height=chain_entry.scanned_height,
                    last_completed_tick_at=chain_entry.last_completed_tick_at,
                    unusable_wallet_count=chain_entry.unusable_wallet_count,
                    confirmed_tip_lagging_since=chain_entry.confirmed_tip_lagging_since,
                )
        return self.report_sidecar_failure(MoneroSidecarFailureKind.CHAIN_NOT_FOLLOWED, route=HEALTH_ROUTE)

    async def check_transaction(
        self, chain_key: str, *, transaction_id: str, invoice_id: str
    ) -> MoneroTransactionCheck | MoneroSidecarFailureKind:
        return await self.request_sidecar(
            TRANSACTION_CHECKS_ROUTE,
            method="POST",
            result_model=MoneroTransactionCheck,
            json_body={"chain_key": chain_key, "txid": transaction_id, "invoice_id": invoice_id},
            request_timeout=TRANSACTION_CHECK_TIMEOUT,
        )
