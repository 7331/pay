"""Decides who may make one more invoice (PLAN.md section 9). Browser invoices count per network under a lock, so a
burst cannot pass the cap, and the IPv6 /64's lock always comes before its /48's. The cap on a chain's public invoices
has no lock, since every payer on that chain would have to wait in one line for it."""

from datetime import UTC, datetime
from http import HTTPStatus
import math

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, SecretStr
import structlog

from app.payments.invoices.configuration import InvoiceSettings
from app.payments.invoices.creation_channel_facts_service import CreationChannelFactsService
from app.payments.invoices.creation_limit_repository import InvoiceCreationLimitRepository
from app.payments.invoices.enums import InvoiceCreationChannel
from app.payments.invoices.models import NewInvoice
from app.shared.client_network import ClientNetworkHasher
from app.shared.enums import RequestErrorCode

# The watcher closes a lapsed invoice on its next tick (chains.toml `poll_interval_seconds`, 1-2 s): a little room.
WATCHER_CLOSE_MARGIN_SECONDS = 5
logger = structlog.get_logger(__name__)

# A full chain frees up as public invoices are paid or run out of time; no one invoice's clock says when.
PUBLIC_INVOICE_CAPACITY_RETRY_AFTER_SECONDS = 300


class AdmittedClientNetwork(BaseModel):
    """The client network hashes a web invoice keeps: its /64 (or IPv4 address) and, from IPv6, its /48."""

    model_config = ConfigDict(frozen=True)

    client_ip_hash: str
    client_ipv6_48_hash: str | None


class InvoiceCreationLimits:
    def __init__(
        self,
        *,
        repository: InvoiceCreationLimitRepository,
        invoice_settings: InvoiceSettings,
        ip_hash_salt: SecretStr,
    ) -> None:
        self.repository = repository
        self.invoice_settings = invoice_settings
        self.ip_hash_salt = ip_hash_salt

    async def admit_invoice_creation(
        self, account_id: int | None, *, client_ip_address: str | None, creation_channel: InvoiceCreationChannel
    ) -> AdmittedClientNetwork | None:
        """Refuses past the cap that applies; answers the client network hashes a web invoice keeps (None for an API
        token's or a schedule's: no payer's network made it)."""
        if CreationChannelFactsService().is_capped_per_account(creation_channel) and account_id is not None:
            maximum_open_invoices = self.invoice_settings.maximum_open_invoices_per_account
            if await self.repository.count_open_invoices_for_account(account_id) >= maximum_open_invoices:
                raise HTTPException(
                    status_code=HTTPStatus.TOO_MANY_REQUESTS, detail=RequestErrorCode.TOO_MANY_OPEN_INVOICES
                )
            return None
        if client_ip_address is None:
            raise ValueError("a web invoice is counted against the network that made it")
        ip_hash_salt = self.ip_hash_salt.get_secret_value()
        client_ip_hash = ClientNetworkHasher().hash_client_network(client_ip_address, salt=ip_hash_salt)
        await self.repository.lock_client_ip_hash(client_ip_hash)
        maximum_open_invoices = self.invoice_settings.maximum_open_invoices_per_ip
        if await self.repository.count_open_invoices_for_ip_hash(client_ip_hash) >= maximum_open_invoices:
            raise self.build_too_many_open_invoices_error(
                await self.repository.find_soonest_clock_close_for_ip_hash(client_ip_hash),
            )
        client_ipv6_48_hash = ClientNetworkHasher().hash_client_ipv6_48_network(client_ip_address, salt=ip_hash_salt)
        if client_ipv6_48_hash is not None:
            await self.repository.lock_client_ip_hash(client_ipv6_48_hash)
            maximum_open_invoices = self.invoice_settings.maximum_open_invoices_per_ipv6_48
            if await self.repository.count_open_invoices_for_ipv6_48_hash(client_ipv6_48_hash) >= maximum_open_invoices:
                raise self.build_too_many_open_invoices_error(
                    await self.repository.find_soonest_clock_close_for_ipv6_48_hash(client_ipv6_48_hash),
                )
        return AdmittedClientNetwork(client_ip_hash=client_ip_hash, client_ipv6_48_hash=client_ipv6_48_hash)

    async def admit_public_invoice_on_chains(
        self, new_invoice: NewInvoice, *, chain_keys: list[str], creation_channel: InvoiceCreationChannel
    ) -> None:
        """Refuses a public invoice (signed out, or a quantity link's payer) while any chain it offers already has
        ``PAY_MAXIMUM_OPEN_PUBLIC_INVOICES_PER_CHAIN`` open public invoices; any other invoice passes."""
        is_public_invoice = new_invoice.account_id is None or new_invoice.payment_link_id is not None
        if creation_channel is not InvoiceCreationChannel.WEB or not is_public_invoice:
            return
        maximum_open_public_invoices = self.invoice_settings.maximum_open_public_invoices_per_chain
        open_public_invoices_by_chain = await self.repository.count_open_public_invoices_by_chain(chain_keys)
        for chain_key, waiting_public_invoice_count in open_public_invoices_by_chain.items():
            if waiting_public_invoice_count < maximum_open_public_invoices:
                continue
            logger.warning(
                "Public invoice refused: the chain's public invoice capacity is reached",
                chain_key=chain_key,
                waiting_public_invoice_count=waiting_public_invoice_count,
            )
            raise HTTPException(
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
                detail=RequestErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED,
                headers={"Retry-After": str(PUBLIC_INVOICE_CAPACITY_RETRY_AFTER_SECONDS)},
            )

    def build_too_many_open_invoices_error(self, soonest_clock_close: datetime | None) -> HTTPException:
        """The cap's refusal, with ``Retry-After`` at the moment the first open invoice closes by the clock plus one
        watcher tick, so a signed-out maker (who cannot cancel) is told when a slot frees up (UX-026, 2026-10-11).
        Without such a clock there is no honest time, so no ``Retry-After`` (RFC 6585 section 4 makes it optional)."""
        if soonest_clock_close is None:
            return HTTPException(
                status_code=HTTPStatus.TOO_MANY_REQUESTS, detail=RequestErrorCode.TOO_MANY_OPEN_INVOICES
            )
        seconds_until_close = math.ceil((soonest_clock_close - datetime.now(UTC)).total_seconds())
        retry_after_seconds = max(0, seconds_until_close) + WATCHER_CLOSE_MARGIN_SECONDS
        return HTTPException(
            status_code=HTTPStatus.TOO_MANY_REQUESTS,
            detail=RequestErrorCode.TOO_MANY_OPEN_INVOICES,
            headers={"Retry-After": str(retry_after_seconds)},
        )
