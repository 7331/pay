from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
import ipaddress

import httpx

from app.config import ApplicationSettings
from app.infrastructure.rate_limit.limiter import RateLimiter
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.lifespan.resources import ApiResources
from app.lifespan.store_opener import StoreOpener
from app.payments.account_events.stream_service import AccountEventStreamService
from app.payments.account_webhooks.configuration import AccountWebhookConfigurationReader
from app.payments.account_webhooks.delivery_service import AccountWebhookDeliveryService
from app.payments.chain_watcher.ip_api_key_alert_service import IpApiKeyAlertService
from app.payments.chain_watcher.watcher_liveness_service import WatcherLivenessService
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.invoice_schedules.configuration import InvoiceScheduleSettings
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIdsParser
from app.payments.pages.sandbox_page_reader import FRONTEND_PAGE_PATH, SandboxPageReader
from app.payments.settlements.configuration import SettlementConfigurationReader
from app.payments.static_deposit_addresses.configuration import StaticDepositAddressSettings

DATABASE_POOL_SIZE = 5
# The API's side transaction engine: a fresh passkey check's consumption commits there (Database's docstring).
SIDE_TRANSACTION_POOL_SIZE = 2


class ApiResourcesOpener:
    """Opens the API process's clients once and wires its long-lived services.

    Startup refuses a schema behind Alembic head, an RPC endpoint serving another chain id, and any operator key variable
    that is set. The internet-facing API never holds an operator key, not even its address (2026-10-13): a sweep it asks
    for names the zero address and the runner picks a sweeper when it signs, a refund is always signed by the refund key,
    and the compose files blank the key variables for the api service. The watcher and the CLI (run in the watcher
    container) read the keys. Migrations are a deploy step (the compose ``migrate`` service).
    """

    def refuse_operator_keys_in_api_process(self) -> None:
        names = SettlementConfigurationReader().find_set_operator_key_variable_names()
        if names:
            raise RuntimeError(
                f"the API process must not hold operator keys, but {', '.join(names)} is set: blank it for the api "
                "service (docker-compose.yml)"
            )

    def parse_trusted_proxy_addresses(self, trusted_proxy_addresses_text: str) -> frozenset[str]:
        return frozenset(
            str(ipaddress.ip_address(address.strip()))
            for address in trusted_proxy_addresses_text.split(",")
            if address.strip()
        )

    @asynccontextmanager
    async def open_api_resources(self) -> AsyncGenerator[ApiResources]:
        self.refuse_operator_keys_in_api_process()
        async with AsyncExitStack() as exit_stack:
            application_settings = ApplicationSettings()
            database, redis_client = await StoreOpener().open_stores(
                exit_stack,
                application_settings=application_settings,
                application_name="pay-api",
                pool_size=DATABASE_POOL_SIZE,
                side_transaction_pool_size=SIDE_TRANSACTION_POOL_SIZE,
            )
            enabled_chains = EnabledChainsReader().read_enabled_chains()
            webhook_switches = AccountWebhookConfigurationReader().read_local_fork_webhook_switches(enabled_chains)
            invoice_wiring = await InvoiceWiringOpener().open_invoice_wiring(
                exit_stack,
                enabled_chains=enabled_chains,
                operator_key_addresses={},
                webhook_allow_private_hosts=webhook_switches.allow_private_hosts,
                application_settings=application_settings,
            )
            operator_alert_account_id = OperatorAccountIdsParser().find_operator_alert_account_id(
                invoice_wiring.invoice_settings.operator_account_ids_text
            )
            # Webhooks: no redirects (Standard Webhooks treats a 3xx as a failure) and no proxy from the environment. Each
            # request goes to the receiver's checked IP with its hostname as TLS SNI, and httpcore 1.0 reuses a pooled
            # connection by scheme, IP and port alone (``Connection.can_handle_request``), so a kept-alive connection to one
            # receiver could carry another's request on the same IP (two sites behind one CDN) without that hostname's
            # certificate check: webhooks keep no connection alive (one TLS handshake per attempt, at most 20 per 2 s pass).
            # Discord messages only ever go to one host, so its own client keeps them alive.
            webhook_http_client = await exit_stack.enter_async_context(
                httpx.AsyncClient(
                    follow_redirects=False, trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
                )
            )
            discord_http_client = await exit_stack.enter_async_context(
                httpx.AsyncClient(follow_redirects=False, trust_env=False)
            )
            yield ApiResources(
                database=database,
                redis_client=redis_client,
                rate_limiter=RateLimiter(redis_client.client),
                trusted_proxy_addresses=self.parse_trusted_proxy_addresses(
                    application_settings.trusted_proxy_addresses_text
                ),
                chains_service=invoice_wiring.chains_service,
                invoice_wiring=invoice_wiring,
                # The chains the watcher watches (watcher_resources_opener.py): EVM chains with a factory address, and
                # Monero chains while a sidecar is configured (with none they idle on purpose, MoneroChainsIdle).
                watcher_liveness_service=WatcherLivenessService(
                    watched_chains=[
                        *(
                            chain
                            for chain in invoice_wiring.chains_service.evm_chains
                            if chain.key in invoice_wiring.factory_clients
                        ),
                        *(
                            invoice_wiring.chains_service.monero_chains
                            if invoice_wiring.monero_sidecar_is_configured
                            else []
                        ),
                    ],
                    redis=redis_client.client,
                    session_factory=database.session_factory,
                    operator_alert_account_id=operator_alert_account_id,
                    public_base_url=invoice_wiring.public_base_url,
                    chains_service=invoice_wiring.chains_service,
                ),
                ip_api_key_alert_service=IpApiKeyAlertService(
                    redis=redis_client.client,
                    session_factory=database.session_factory,
                    operator_alert_account_id=operator_alert_account_id,
                    public_base_url=invoice_wiring.public_base_url,
                    chains_service=invoice_wiring.chains_service,
                ),
                account_webhook_delivery_service=AccountWebhookDeliveryService(
                    session_factory=database.session_factory,
                    webhook_http_client=webhook_http_client,
                    discord_http_client=discord_http_client,
                    redis=redis_client.client,
                    invoice_salt_seed=invoice_wiring.invoice_settings.invoice_salt_seed,
                    allow_private_hosts=webhook_switches.allow_private_hosts,
                    e2e_discord_api_base_url=webhook_switches.e2e_discord_api_base_url,
                    public_base_url=invoice_wiring.public_base_url,
                    chains_service=invoice_wiring.chains_service,
                    operator_alert_account_id=operator_alert_account_id,
                ),
                account_event_stream_service=AccountEventStreamService(
                    session_factory=database.session_factory,
                    public_base_url=invoice_wiring.public_base_url,
                    chains_service=invoice_wiring.chains_service,
                ),
                operator_alert_account_id=operator_alert_account_id,
                webhook_allow_private_hosts=webhook_switches.allow_private_hosts,
                maximum_invoice_schedules_per_account=InvoiceScheduleSettings().maximum_invoice_schedules_per_account,
                maximum_static_deposit_addresses_per_account=(
                    StaticDepositAddressSettings().maximum_static_deposit_addresses_per_account
                ),
                sandbox=application_settings.sandbox,
                sandbox_page_html=(
                    SandboxPageReader().read_sandbox_page_html(FRONTEND_PAGE_PATH)
                    if application_settings.sandbox
                    else None
                ),
            )
