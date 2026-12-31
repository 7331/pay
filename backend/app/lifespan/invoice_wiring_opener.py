import asyncio
from collections.abc import Sequence
from contextlib import AsyncExitStack
import functools

import httpx
import structlog

from app.config import ApplicationSettings
from app.infrastructure.chainlink_api.client import ChainlinkAPIClient
from app.infrastructure.deposit_factory_api.client import DepositFactoryAPIClient
from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.monero_sidecar_api.client import MoneroSidecarAPIClient
from app.infrastructure.monero_sidecar_api.configuration import MoneroSidecarSettings
from app.payments.account_webhooks.service import AccountWebhookService
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration, MoneroChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.invoices.configuration import InvoiceConfigurationReader
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.configuration import OperatorKeyRing, read_operator_key_ring
from app.payments.sign_up_screening.configuration import ScreeningSettings
from app.payments.static_deposit_addresses.gateway_deposit_address_service import GatewayDepositAddressService

logger = structlog.get_logger(__name__)


def read_operator_key_rings(enabled_chains: list[ChainConfiguration]) -> dict[str, OperatorKeyRing]:
    """Each enabled chain's refund and sweeper keys; a chain with no refund key is absent."""
    operator_key_rings: dict[str, OperatorKeyRing] = {}
    for chain in enabled_chains:
        match chain:
            case EVMChainConfiguration():
                if key_ring := read_operator_key_ring(chain.key):
                    operator_key_rings[chain.key] = key_ring
            case MoneroChainConfiguration():
                continue
    return operator_key_rings


def collect_key_addresses(operator_key_rings: dict[str, OperatorKeyRing]) -> dict[str, dict[str, OperatorKeyRole]]:
    return {chain_key: key_ring.addresses for chain_key, key_ring in operator_key_rings.items()}


class InvoiceWiringOpener:
    """Opens the clients every invoice service is built from; a node that serves another chain id stops the start. Making
    one reads the settings, so make it before you open anything."""

    def __init__(self, *, application_settings: ApplicationSettings) -> None:
        self.public_base_url = application_settings.public_base_url
        self.invoice_settings = InvoiceConfigurationReader().read_invoice_settings()
        self.screening_settings = ScreeningSettings()
        self.monero_sidecar_url = MoneroSidecarSettings().monero_sidecar_url

    async def open_monero_sidecar(
        self, exit_stack: AsyncExitStack, *, chains_service: ChainsService
    ) -> MoneroSidecarAPIClient:
        """The Monero scanner's client. Without a Monero chain or ``PAY_MONERO_SIDECAR_URL``
        everything that needs it answers ``monero_sidecar_unavailable`` (503), so nobody can set a wallet or make an XMR
        invoice. It follows no redirect and takes no proxy from the environment, since the URL is the compose network's
        own."""
        monero_sidecar_http_client = await exit_stack.enter_async_context(
            httpx.AsyncClient(follow_redirects=False, trust_env=False)
        )
        return MoneroSidecarAPIClient(
            http_client=monero_sidecar_http_client,
            base_url=self.monero_sidecar_url if chains_service.monero_chains else "",
        )

    def open_rpc_client(
        self,
        exit_stack: AsyncExitStack,
        *,
        chain_id: int,
        rpc_urls: Sequence[str],
        trusted_rpc_urls: Sequence[str] = (),
    ) -> EVMRPCClient:
        rpc_client = EVMRPCClient(chain_id=chain_id, rpc_urls=rpc_urls, trusted_rpc_urls=trusted_rpc_urls)
        exit_stack.push_async_callback(rpc_client.close)
        return rpc_client

    async def open_chain_clients(
        self, exit_stack: AsyncExitStack, *, chains_service: ChainsService
    ) -> tuple[dict[str, EVMRPCClient], dict[str, ChainlinkAPIClient]]:
        """Every client's chain id is checked side by side, so chains whose nodes hang cost the start one timeout."""
        rpc_clients: dict[str, EVMRPCClient] = {}
        chainlink_clients: dict[str, ChainlinkAPIClient] = {}
        for chain in chains_service.evm_chains:
            rpc_client = self.open_rpc_client(
                exit_stack,
                chain_id=chain.chain_id,
                rpc_urls=chain.rpc_urls,
                trusted_rpc_urls=chain.trusted_rpc_urls,
            )
            rpc_clients[chain.key] = rpc_client
            # An EVM chain prices over its own client unless it names price endpoints of its own.
            if chain.price_rpc_urls:
                rpc_client = self.open_rpc_client(
                    exit_stack, chain_id=chain.price_chain_id, rpc_urls=chain.price_rpc_urls
                )
            chainlink_clients[chain.key] = ChainlinkAPIClient(rpc_client=rpc_client)
        # A Monero chain has no RPC client of its own. It prices over the client of the enabled chain its
        # ``price_chain_key`` names (one boot dependency, not two), and only with that chain off over ``price_rpc_urls``,
        # shared by the Monero chains that name the same price chain.
        price_rpc_clients = dict(rpc_clients)
        for chain in chains_service.monero_chains:
            if (price_rpc_client := price_rpc_clients.get(chain.price_chain_key)) is None:
                price_rpc_client = self.open_rpc_client(
                    exit_stack, chain_id=chain.price_chain_id, rpc_urls=chain.price_rpc_urls
                )
                price_rpc_clients[chain.price_chain_key] = price_rpc_client
            if chain.price_chain_key in rpc_clients and price_rpc_client.chain_id != chain.price_chain_id:
                raise ValueError(
                    f"chains.{chain.key}: price_chain_key {chain.price_chain_key} is not chain {chain.price_chain_id}"
                )
            chainlink_clients[chain.key] = ChainlinkAPIClient(rpc_client=price_rpc_client)
        # A set: chains that share a client check it once.
        opened_clients = {*rpc_clients.values(), *(client.rpc_client for client in chainlink_clients.values())}
        async with asyncio.TaskGroup() as task_group:
            endpoint_checks = [task_group.create_task(client.check_endpoints()) for client in opened_clients]
        if wrong_hosts := [host for check in endpoint_checks for host in check.result()]:
            raise ValueError(f"RPC endpoints that serve another chain than configured: {', '.join(wrong_hosts)}")
        return rpc_clients, chainlink_clients

    async def open_invoice_wiring(
        self,
        exit_stack: AsyncExitStack,
        *,
        enabled_chains: list[ChainConfiguration],
        operator_key_addresses: dict[str, dict[str, OperatorKeyRole]],
        webhook_allow_private_hosts: bool,
    ) -> InvoiceWiring:
        """The chains' RPC, factory and Chainlink clients, ip-api, and the settings every invoice service reads. The API
        passes no operator key addresses, since it holds no key."""
        if not enabled_chains:
            logger.warning(
                "No chain is enabled; nobody can make an invoice and no payment is watched",
                missing_setting="PAY_ENABLED_CHAINS",
            )
        chains_service = ChainsService(
            chains=enabled_chains, switched_off_chains=EnabledChainsReader().read_switched_off_chains()
        )
        rpc_clients, chainlink_clients = await self.open_chain_clients(exit_stack, chains_service=chains_service)
        monero_sidecar = await self.open_monero_sidecar(exit_stack, chains_service=chains_service)
        return InvoiceWiring(
            chains_service=chains_service,
            rpc_clients=rpc_clients,
            factory_clients={
                chain.key: DepositFactoryAPIClient(chain.factory_address)
                for chain in chains_service.evm_chains
                if chain.factory_address is not None
            },
            chainlink_clients=chainlink_clients,
            monero_sidecar=monero_sidecar,
            operator_key_addresses=operator_key_addresses,
            invoice_settings=self.invoice_settings,
            screening_settings=self.screening_settings,
            public_base_url=self.public_base_url,
            invoice_callback_url_check=lambda session, account_id: functools.partial(
                AccountWebhookService(
                    session,
                    public_base_url=self.public_base_url,
                    chains_service=chains_service,
                    invoice_settings=self.invoice_settings,
                    allow_private_hosts=webhook_allow_private_hosts,
                ).check_invoice_callback_url,
                account_id=account_id,
            ),
            gateway_deposit_address_check=lambda session: (
                GatewayDepositAddressService(session).is_gateway_deposit_address
            ),
        )
