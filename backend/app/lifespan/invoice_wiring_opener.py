from contextlib import AsyncExitStack

import httpx

from app.config import ApplicationSettings
from app.infrastructure.chainlink_api.client import ChainlinkApiClient
from app.infrastructure.deposit_factory_api.client import DepositFactoryApiClient
from app.infrastructure.evm_rpc_api.client import EvmRpcClient
from app.infrastructure.ip_api.client import IpApiClient
from app.infrastructure.ip_api.configuration import IpApiSettings
from app.infrastructure.monero_sidecar_api.client import MoneroSidecarApiClient
from app.infrastructure.monero_sidecar_api.configuration import MoneroSidecarSettings
from app.payments.account_webhooks.webhook_service_builder import AccountWebhookServiceBuilder
from app.payments.chains.models import ChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.invoices.configuration import InvoiceConfigurationReader
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.monero_wallets.models import MoneroSidecar, UnavailableMoneroSidecar
from app.payments.monero_wallets.view_key_cipher import MoneroViewKeyCipher
from app.payments.settlements.operator_keys import OperatorKeyAddresses
from app.payments.sign_up_screening.configuration import ScreeningSettings
from app.payments.static_deposit_addresses.gateway_deposit_address_service import GatewayDepositAddressService


class InvoiceWiringOpener:
    """Opens the clients every invoice service is built from; refuses an RPC endpoint serving another chain id."""

    async def open_monero_sidecar(
        self, exit_stack: AsyncExitStack, *, chains_service: ChainsService, monero_sidecar_url: str
    ) -> MoneroSidecar:
        """The scanner sidecar's client for every Monero port (PLAN.md section 14): wallet checks, subaddresses, the tip and
        txid checks. Only with a Monero chain enabled and ``PAY_MONERO_SIDECAR_URL`` set; otherwise every call is
        ``monero_sidecar_unavailable`` (503), so wallets cannot be set, XMR invoices are refused and Monero ticks credit
        nothing. No redirects and no proxy from the environment: the URL is the compose network's own."""
        if not chains_service.monero_chains or not monero_sidecar_url:
            return UnavailableMoneroSidecar()
        monero_sidecar_http_client = await exit_stack.enter_async_context(
            httpx.AsyncClient(follow_redirects=False, trust_env=False)
        )
        return MoneroSidecarApiClient(http_client=monero_sidecar_http_client, base_url=monero_sidecar_url)

    async def open_chain_clients(
        self, exit_stack: AsyncExitStack, *, chains_service: ChainsService
    ) -> tuple[dict[str, EvmRpcClient], dict[str, ChainlinkApiClient]]:
        rpc_clients: dict[str, EvmRpcClient] = {}
        chainlink_clients: dict[str, ChainlinkApiClient] = {}
        # An EVM chain has its own RPC client and prices over it unless it names price endpoints (Amoy reads mainnet
        # feeds over its own). A Monero chain has no RPC client of its own (PLAN.md section 14): it prices over the enabled
        # EVM chain whose `chain_id` is its `price_chain_id` (Polygon's client, so Polygon's boot gains no second chain-id
        # check of its own URLs), and only with no such chain enabled over a client of its `price_rpc_urls`, shared by
        # every Monero chain that names the same price chain.
        for chain in chains_service.evm_chains:
            rpc_client = EvmRpcClient(chain_id=chain.chain_id, rpc_urls=chain.rpc_urls)
            exit_stack.push_async_callback(rpc_client.close)
            await rpc_client.verify_chain_id()
            rpc_clients[chain.key] = rpc_client
            price_rpc_client = rpc_client
            if chain.price_rpc_urls:
                price_rpc_client = EvmRpcClient(chain_id=chain.price_chain_id, rpc_urls=chain.price_rpc_urls)
                exit_stack.push_async_callback(price_rpc_client.close)
                await price_rpc_client.verify_chain_id()
            chainlink_clients[chain.key] = ChainlinkApiClient(rpc_client=price_rpc_client)
        monero_price_rpc_clients_by_chain_key: dict[str, EvmRpcClient] = {}
        for chain in chains_service.monero_chains:
            # The feeds are read over `price_chain_key`'s own client when that chain is enabled (one boot dependency,
            # not two), else over `price_rpc_urls`, shared by the Monero chains that name the same price chain.
            price_rpc_client = rpc_clients.get(chain.price_chain_key)
            if price_rpc_client is not None and price_rpc_client.chain_id != chain.price_chain_id:
                raise ValueError(
                    f"chains.{chain.key}: price_chain_key {chain.price_chain_key} is not chain {chain.price_chain_id}"
                )
            if price_rpc_client is None:
                price_rpc_client = monero_price_rpc_clients_by_chain_key.get(chain.price_chain_key)
            if price_rpc_client is None:
                price_rpc_client = EvmRpcClient(chain_id=chain.price_chain_id, rpc_urls=chain.price_rpc_urls)
                exit_stack.push_async_callback(price_rpc_client.close)
                await price_rpc_client.verify_chain_id()
                monero_price_rpc_clients_by_chain_key[chain.price_chain_key] = price_rpc_client
            chainlink_clients[chain.key] = ChainlinkApiClient(rpc_client=price_rpc_client)
        return rpc_clients, chainlink_clients

    async def open_invoice_wiring(
        self,
        exit_stack: AsyncExitStack,
        *,
        enabled_chains: list[ChainConfiguration],
        operator_key_addresses: dict[str, OperatorKeyAddresses],
        webhook_allow_private_hosts: bool,
        application_settings: ApplicationSettings | None,
    ) -> InvoiceWiring:
        """The chains' RPC, factory and Chainlink clients, ip-api, and the settings every invoice service reads. The API
        passes no operator key addresses (``api_resources_opener.py``). ``application_settings`` is None in the one process
        that opens no store and so has not read them yet: they are read here, last."""
        chains_service = ChainsService(chains=enabled_chains)
        rpc_clients, chainlink_clients = await self.open_chain_clients(exit_stack, chains_service=chains_service)
        ip_api_key = IpApiSettings().ip_api_key
        ip_api_client: IpApiClient | None = None
        if ip_api_key.get_secret_value():
            ip_api_http_client = await exit_stack.enter_async_context(httpx.AsyncClient())
            ip_api_client = IpApiClient(http_client=ip_api_http_client, api_key=ip_api_key)
        monero_sidecar_url = MoneroSidecarSettings().monero_sidecar_url
        monero_sidecar = await self.open_monero_sidecar(
            exit_stack, chains_service=chains_service, monero_sidecar_url=monero_sidecar_url
        )
        invoice_settings = InvoiceConfigurationReader().read_invoice_settings()
        screening_settings = ScreeningSettings()
        if application_settings is None:
            application_settings = ApplicationSettings()
        public_base_url = application_settings.public_base_url.rstrip("/")
        return InvoiceWiring(
            chains_service=chains_service,
            rpc_clients=rpc_clients,
            factory_clients={
                chain.key: DepositFactoryApiClient(chain.factory_address)
                for chain in chains_service.evm_chains
                if chain.factory_address is not None
            },
            chainlink_clients=chainlink_clients,
            ip_api_client=ip_api_client,
            monero_sidecar=monero_sidecar,
            monero_sidecar_is_configured=bool(monero_sidecar_url),
            monero_private_view_key_encryption_key=MoneroViewKeyCipher().derive_encryption_key(
                invoice_settings.invoice_salt_seed
            ),
            operator_key_addresses=operator_key_addresses,
            invoice_settings=invoice_settings,
            screening_settings=screening_settings,
            public_base_url=public_base_url,
            invoice_callback_url_check=AccountWebhookServiceBuilder(
                public_base_url=public_base_url,
                chains_service=chains_service,
                invoice_salt_seed=invoice_settings.invoice_salt_seed,
                allow_private_hosts=webhook_allow_private_hosts,
            ).build_account_webhook_service,
            gateway_deposit_address_check=GatewayDepositAddressService,
        )
