import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import ipaddress

from fastapi import FastAPI
import httpx
import structlog

from app.config import ApplicationSettings
from app.infrastructure.rate_limit.limiter import RateLimiter
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.lifespan.process_loop_runner import ProcessLoopRunner
from app.lifespan.resources import APILifespanState, APIResources
from app.lifespan.store_opener import StoreOpener
from app.payments.account_events.stream_service import POLL_INTERVAL_SECONDS, AccountEventStreamService
from app.payments.account_webhooks.configuration import AccountWebhookConfigurationReader
from app.payments.account_webhooks.delivery_service import DELIVERY_INTERVAL_SECONDS, AccountWebhookDeliveryService
from app.payments.chain_watcher.ip_api_key_alert_service import IP_API_KEY_CHECK_INTERVAL_SECONDS, IPAPIKeyAlertService
from app.payments.chain_watcher.watcher_liveness_service import (
    WATCHER_LIVENESS_CHECK_INTERVAL_SECONDS,
    WatcherLivenessService,
)
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.invoice_schedules.configuration import InvoiceScheduleSettings
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIDsParser
from app.payments.pages.service import PageService
from app.payments.settlements.configuration import SettlementConfigurationReader
from app.payments.sign_up_screening.service import SignUpScreeningService
from app.payments.static_deposit_addresses.configuration import StaticDepositAddressSettings

logger = structlog.get_logger(__name__)

DATABASE_POOL_SIZE = 5
# The API's side transaction engine: a fresh passkey check's consumption commits there (Database's docstring).
SIDE_TRANSACTION_POOL_SIZE = 2


class APILifespan:
    """Opens the API's resources, serves, and closes them. The API's own loops (webhook and Discord delivery, the event
    streams' poller, the watcher and ip-api key checks) run beside the requests and stop on shutdown."""

    def raise_if_operator_keys_are_set(self) -> None:
        """The API faces the internet, so it does not start while an operator key variable is set."""
        if names := SettlementConfigurationReader().find_set_operator_key_variable_names():
            raise RuntimeError(
                f"the API process must not hold operator keys, but {', '.join(names)} is set: blank it for the api "
                "service (docker-compose.yml)"
            )

    def parse_trusted_proxy_addresses(self, trusted_proxy_addresses_text: str) -> frozenset[str]:
        try:
            return frozenset(
                str(ipaddress.ip_address(address.strip()))
                for address in trusted_proxy_addresses_text.split(",")
                if address.strip()
            )
        except ValueError as error:
            raise ValueError(f"PAY_TRUSTED_PROXY_ADDRESSES: {error}") from error

    @asynccontextmanager
    async def open_api_resources(self) -> AsyncGenerator[APIResources]:
        """Reads every setting first, so a wrong one stops the start before anything is open. The API does not start with
        a schema behind Alembic head or a node on another chain id either. Migrations run in the deploy, never here."""
        self.raise_if_operator_keys_are_set()
        application_settings = ApplicationSettings()
        trusted_proxy_addresses = self.parse_trusted_proxy_addresses(application_settings.trusted_proxy_addresses_text)
        maximum_invoice_schedules_per_account = InvoiceScheduleSettings().maximum_invoice_schedules_per_account
        maximum_static_deposit_addresses_per_account = (
            StaticDepositAddressSettings().maximum_static_deposit_addresses_per_account
        )
        enabled_chains = EnabledChainsReader().read_enabled_chains()
        webhook_switches = AccountWebhookConfigurationReader().read_local_fork_webhook_switches(enabled_chains)
        invoice_wiring_opener = InvoiceWiringOpener(application_settings=application_settings)
        operator_alert_account_id = OperatorAccountIDsParser().find_operator_alert_account_id(
            invoice_wiring_opener.invoice_settings.operator_account_ids_text
        )
        async with AsyncExitStack() as exit_stack:
            database, redis_client = await StoreOpener().open_stores(
                exit_stack,
                application_settings=application_settings,
                application_name="pay-api",
                pool_size=DATABASE_POOL_SIZE,
                side_transaction_pool_size=SIDE_TRANSACTION_POOL_SIZE,
            )
            invoice_wiring = await invoice_wiring_opener.open_invoice_wiring(
                exit_stack,
                enabled_chains=enabled_chains,
                operator_key_addresses={},
                webhook_allow_private_hosts=webhook_switches.allow_private_hosts,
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
            yield APIResources(
                database=database,
                redis_client=redis_client,
                rate_limiter=RateLimiter(redis_client.client),
                trusted_proxy_addresses=trusted_proxy_addresses,
                invoice_wiring=invoice_wiring,
                # The chains the watcher watches (watcher_lifespan.py): EVM chains with a factory address, and Monero
                # chains while a sidecar is configured (with none they idle on purpose).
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
                ip_api_key_alert_service=IPAPIKeyAlertService(
                    sign_up_screening_service=SignUpScreeningService(
                        redis_client.client,
                        ip_api_client=invoice_wiring.ip_api_client,
                        settings=invoice_wiring.screening_settings,
                    ),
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
                maximum_invoice_schedules_per_account=maximum_invoice_schedules_per_account,
                maximum_static_deposit_addresses_per_account=maximum_static_deposit_addresses_per_account,
                page_service=PageService(sandbox=application_settings.sandbox),
            )

    async def run_api_loops(self, resources: APIResources) -> None:
        """The API process's background work, until cancelled. The streams' poller works only while a stream is open."""
        webhook_delivery_service = resources.account_webhook_delivery_service
        await ProcessLoopRunner().run_process_loops(
            [
                (
                    resources.account_event_stream_service.poll_subscribed_account_events,
                    "account_event_stream_poller",
                    POLL_INTERVAL_SECONDS,
                ),
                (
                    resources.watcher_liveness_service.check_watcher_heartbeats,
                    "watcher_liveness",
                    WATCHER_LIVENESS_CHECK_INTERVAL_SECONDS,
                ),
                (
                    resources.ip_api_key_alert_service.check_ip_api_key_rejection,
                    "ip_api_key_alert",
                    IP_API_KEY_CHECK_INTERVAL_SECONDS,
                ),
                (
                    webhook_delivery_service.deliver_account_webhooks,
                    "account_webhook_delivery",
                    DELIVERY_INTERVAL_SECONDS,
                ),
                (
                    webhook_delivery_service.deliver_account_discord_messages,
                    "account_discord_delivery",
                    DELIVERY_INTERVAL_SECONDS,
                ),
            ]
        )

    @asynccontextmanager
    async def run_lifespan(self, _application: FastAPI) -> AsyncGenerator[APILifespanState]:
        async with self.open_api_resources() as resources:
            api_loops_task = asyncio.create_task(self.run_api_loops(resources))
            logger.info("Application started")
            try:
                yield {"resources": resources}
            finally:
                api_loops_task.cancel()
                with suppress(asyncio.CancelledError):
                    await api_loops_task
        logger.info("Application stopped")
