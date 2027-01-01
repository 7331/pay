"""Opens the API's resources, serves, and closes them. The API's own loops (webhook and Discord delivery, the event
streams' poller, the watcher and ip-api key checks) run beside the requests and stop on shutdown."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import ipaddress

from coingecko_mobile_api.client import CoinGeckoClient, open_http_client
from fastapi import FastAPI
import httpx2
import structlog

from app.infrastructure.ip_api.client import IPAPIClient
from app.infrastructure.rate_limit.limiter import RateLimiter
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.lifespan.models import APILifespanState, APIResources
from app.lifespan.process_loop_runner import run_process_loops
from app.lifespan.store_opener import open_stores
from app.payments.account_events.stream_service import AccountEventStreamService
from app.payments.account_webhooks.configuration import (
    WEBHOOK_DELIVERY_INTERVAL_SECONDS,
    read_local_fork_webhook_switches,
)
from app.payments.account_webhooks.delivery_service import AccountWebhookDeliveryService
from app.payments.chain_watcher.api_alert_checks import APIAlertChecks
from app.payments.chains.coin_logo_service import CoinLogoService
from app.payments.chains.enabled_chains import read_enabled_chains
from app.payments.invoice_schedules.configuration import InvoiceScheduleSettings
from app.payments.settlements.configuration import find_set_operator_key_variable_names
from app.payments.static_deposit_addresses.configuration import StaticDepositAddressSettings
from app.shared.configuration import read_application_settings

logger = structlog.get_logger(__name__)


def raise_if_operator_keys_are_set() -> None:
    """The API faces the internet, so it does not start while an operator key variable is set."""
    if names := find_set_operator_key_variable_names():
        raise RuntimeError(
            f"the API process must not hold operator keys, but {', '.join(names)} is set: blank it for the api "
            "service (docker-compose.yml)"
        )


def parse_trusted_proxy_addresses(trusted_proxy_addresses_text: str) -> frozenset[str]:
    try:
        return frozenset(
            str(ipaddress.ip_address(address.strip()))
            for address in trusted_proxy_addresses_text.split(",")
            if address.strip()
        )
    except ValueError as error:
        raise ValueError(f"PAY_TRUSTED_PROXY_ADDRESSES: {error}") from error


@asynccontextmanager
async def open_api_resources() -> AsyncGenerator[APIResources]:
    """Reads every setting first, so a wrong one stops the start before anything is open. The API does not start with
    a schema behind Alembic head or a node on another chain id either. Migrations run in the deploy, never here."""
    raise_if_operator_keys_are_set()
    application_settings = read_application_settings()
    trusted_proxy_addresses = parse_trusted_proxy_addresses(application_settings.trusted_proxy_addresses_text)
    maximum_invoice_schedules_per_account = InvoiceScheduleSettings().maximum_invoice_schedules_per_account
    maximum_static_deposit_addresses_per_account = (
        StaticDepositAddressSettings().maximum_static_deposit_addresses_per_account
    )
    enabled_chains = read_enabled_chains()
    webhook_settings = read_local_fork_webhook_switches(enabled_chains)
    ip_api_key = application_settings.ip_api_key
    invoice_wiring_opener = InvoiceWiringOpener(application_settings=application_settings)
    async with AsyncExitStack() as exit_stack:
        database, redis_client = await open_stores(
            exit_stack,
            application_settings=application_settings,
            application_name="pay-api",
            pool_size=5,
            # The API's side transaction engine: a fresh passkey check's consumption commits there (Database's
            # docstring).
            side_transaction_pool_size=2,
        )
        invoice_wiring = await invoice_wiring_opener.open_invoice_wiring(
            exit_stack,
            enabled_chains=enabled_chains,
            operator_key_addresses={},
            webhook_allow_private_hosts=webhook_settings.webhook_allow_private_hosts,
        )
        # Webhooks: no redirects (Standard Webhooks treats a 3xx as a failure) and no proxy from the environment. Each
        # request goes to the receiver's checked IP with its hostname as TLS SNI, and httpcore2 reuses a pooled
        # connection by scheme, IP and port alone (``Connection.can_handle_request``), so a kept-alive connection to one
        # receiver could carry another's request on the same IP (two sites behind one CDN) without that hostname's
        # certificate check: webhooks keep no connection alive (one TLS handshake per attempt, at most 20 per 2 s pass).
        # Discord messages only ever go to one host, so its own client keeps them alive.
        webhook_http_client = await exit_stack.enter_async_context(
            httpx2.AsyncClient(
                follow_redirects=False, trust_env=False, limits=httpx2.Limits(max_keepalive_connections=0)
            )
        )
        discord_http_client = await exit_stack.enter_async_context(
            httpx2.AsyncClient(follow_redirects=False, trust_env=False)
        )
        ip_api_client: IPAPIClient | None = None
        if ip_api_key.get_secret_value():
            ip_api_http_client = await exit_stack.enter_async_context(httpx2.AsyncClient(trust_env=False))
            ip_api_client = IPAPIClient(http_client=ip_api_http_client, api_key=ip_api_key)
        coingecko_http_client = await exit_stack.enter_async_context(open_http_client(timeout_seconds=5))
        yield APIResources(
            database=database,
            redis_client=redis_client,
            rate_limiter=RateLimiter(redis_client.client),
            trusted_proxy_addresses=trusted_proxy_addresses,
            invoice_wiring=invoice_wiring,
            ip_api_client=ip_api_client,
            coin_logo_service=CoinLogoService(
                chains_service=invoice_wiring.chains_service,
                coingecko_client=CoinGeckoClient(coingecko_http_client),
                redis=redis_client.client,
            ),
            api_alert_checks=APIAlertChecks(
                redis=redis_client.client,
                session_factory=database.session_factory,
                wiring=invoice_wiring,
            ),
            account_webhook_delivery_service=AccountWebhookDeliveryService(
                session_factory=database.session_factory,
                webhook_http_client=webhook_http_client,
                discord_http_client=discord_http_client,
                redis=redis_client.client,
                wiring=invoice_wiring,
                webhook_settings=webhook_settings,
            ),
            account_event_stream_service=AccountEventStreamService(
                session_factory=database.session_factory,
                redis=redis_client.client,
                public_base_url=invoice_wiring.public_base_url,
                chains_service=invoice_wiring.chains_service,
            ),
            webhook_allow_private_hosts=webhook_settings.webhook_allow_private_hosts,
            maximum_invoice_schedules_per_account=maximum_invoice_schedules_per_account,
            maximum_static_deposit_addresses_per_account=maximum_static_deposit_addresses_per_account,
        )


async def run_api_loops(
    resources: APIResources,
    *,
    # About one watcher tick (chains.toml `poll_interval_seconds`).
    account_event_poll_interval_seconds: float = 2.0,
) -> None:
    """The API process's background work, until cancelled. The streams' poller works only while a stream is open."""
    webhook_delivery_service = resources.account_webhook_delivery_service
    await run_process_loops(
        [
            (
                resources.account_event_stream_service.poll_subscribed_account_events,
                "account_event_stream_poller",
                account_event_poll_interval_seconds,
            ),
            (
                resources.api_alert_checks.check_watcher_heartbeats,
                "watcher_liveness",
                resources.api_alert_checks.check_interval_seconds,
            ),
            (
                resources.api_alert_checks.check_ip_api_key_rejection,
                "ip_api_key_alert",
                resources.api_alert_checks.check_interval_seconds,
            ),
            (
                webhook_delivery_service.deliver_account_webhooks,
                "account_webhook_delivery",
                WEBHOOK_DELIVERY_INTERVAL_SECONDS,
            ),
            (
                webhook_delivery_service.deliver_account_discord_messages,
                "account_discord_delivery",
                WEBHOOK_DELIVERY_INTERVAL_SECONDS,
            ),
        ]
    )


@asynccontextmanager
async def run_lifespan(_application: FastAPI) -> AsyncGenerator[APILifespanState]:
    async with open_api_resources() as resources:
        api_loops_task = asyncio.create_task(run_api_loops(resources))
        logger.info("Application started")
        try:
            yield {"resources": resources}
        finally:
            api_loops_task.cancel()
            with suppress(asyncio.CancelledError):
                await api_loops_task
    logger.info("Application stopped")
