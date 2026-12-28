import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.config import ApplicationSettings
from app.infrastructure.postgres.client import Database
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.lifespan.operator_key_ring_reader import OperatorKeyRingReader
from app.lifespan.process_loop_runner import ProcessLoopRunner
from app.lifespan.resources import WatcherResources
from app.lifespan.store_opener import StoreOpener
from app.payments.account_webhooks.configuration import AccountWebhookConfigurationReader
from app.payments.accounts.service import AccountService
from app.payments.chain_watcher.heartbeat_service import WatcherHeartbeatService
from app.payments.chain_watcher.monero_service import MoneroChainWatcherService
from app.payments.chain_watcher.operator_alert_checks import OperatorAlertChecks
from app.payments.chain_watcher.rescan_service import DepositRescanService
from app.payments.chain_watcher.service import ChainWatcherService
from app.payments.chain_watcher.static_deposit_scan_service import StaticDepositScanService
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration
from app.payments.invoice_schedules.runner_service import (
    SCHEDULED_INVOICE_PASS_INTERVAL_SECONDS,
    ScheduledInvoiceRunner,
)
from app.payments.invoices.chain_readings_service import ChainReadingsService
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIDsParser
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.models import OperationValue, StaticDepositSweepOutcome
from app.payments.settlements.operator_key_maintenance_service import OperatorKeyMaintenanceService
from app.payments.settlements.operator_keys import OperatorKeyRing
from app.payments.settlements.runner_service import SettlementRunner
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService

logger = structlog.get_logger(__name__)

DATABASE_POOL_SIZE = 3
# pg_try_advisory_lock key: "pay-7331 watcher".
WATCHER_ADVISORY_LOCK_KEY = 7331_0001
LOCK_RETRY_SECONDS = 10


class WatcherLifespan:
    """The watcher process: one loop per enabled chain and the invoice schedules' loop, under a
    Postgres advisory lock so a second copy idles."""

    def raise_if_operator_key_is_missing(
        self, enabled_chains: list[ChainConfiguration], *, operator_key_rings: dict[str, OperatorKeyRing]
    ) -> None:
        for chain in enabled_chains:
            match chain:
                case EVMChainConfiguration(factory_address=str()) if chain.key not in operator_key_rings:
                    raise RuntimeError(
                        f"PAY_OPERATOR_PRIVATE_KEY_{chain.key.upper()} is not set; the watcher signs sweeps"
                    )
                case _:
                    continue

    def log_idle_chains(self, wiring: InvoiceWiring, *, watched_chain_keys: set[str]) -> None:
        for chain in wiring.chains_service.evm_chains:
            if chain.key not in watched_chain_keys:
                logger.warning(
                    "Chain enabled but not deployed yet; the watcher skips it",
                    chain_key=chain.key,
                    missing_setting=f"PAY_FACTORY_ADDRESS_{chain.key.upper()}",
                )
        if idle_monero_chain_keys := [
            chain.key for chain in wiring.chains_service.monero_chains if chain.key not in watched_chain_keys
        ]:
            logger.warning(
                "Monero chains enabled with no scanner sidecar configured; the watcher leaves them idle",
                chain_keys=idle_monero_chain_keys,
                missing_setting="PAY_MONERO_SIDECAR_URL",
            )

    async def log_operator_account_problems(self, database: Database, *, wiring: InvoiceWiring) -> None:
        """Once at watcher start: a WARNING when ``PAY_OPERATOR_ACCOUNT_IDS`` is empty, and one for each id it lists that
        no account has."""
        operator_account_ids = OperatorAccountIDsParser().parse_operator_account_ids(
            wiring.invoice_settings.operator_account_ids_text
        )
        if not operator_account_ids:
            logger.warning(
                "No operator account configured; operator alerts are only logged and no invoice gets float refunds",
                missing_setting="PAY_OPERATOR_ACCOUNT_IDS",
            )
            return
        async with database.session_factory() as session:
            account_service = AccountService(
                session, public_base_url=wiring.public_base_url, chains_service=wiring.chains_service
            )
            missing_account_ids = await account_service.list_missing_account_ids(operator_account_ids)
        for missing_account_id in missing_account_ids:
            logger.warning(
                "A configured operator account id names no account",
                account_id=missing_account_id,
                setting="PAY_OPERATOR_ACCOUNT_IDS",
            )

    @asynccontextmanager
    async def open_watcher_resources(self) -> AsyncGenerator[WatcherResources]:
        """Reads every setting first, so a wrong one stops the start before anything is open. The watcher does not start
        with a schema behind Alembic head, a node on another chain id, or a chain that has a factory but no operator key
        either. A chain with no factory yet is logged and not watched, since no invoice can exist on it."""
        application_settings = ApplicationSettings()
        enabled_chains = EnabledChainsReader().read_enabled_chains()
        operator_key_rings = OperatorKeyRingReader().read_operator_key_rings(enabled_chains)
        self.raise_if_operator_key_is_missing(enabled_chains, operator_key_rings=operator_key_rings)
        webhook_settings = AccountWebhookConfigurationReader().read_local_fork_webhook_switches(enabled_chains)
        invoice_wiring_opener = InvoiceWiringOpener(application_settings=application_settings)
        async with AsyncExitStack() as exit_stack:
            database, redis_client = await StoreOpener().open_stores(
                exit_stack,
                application_settings=application_settings,
                application_name="pay-watcher",
                pool_size=DATABASE_POOL_SIZE,
            )
            invoice_wiring = await invoice_wiring_opener.open_invoice_wiring(
                exit_stack,
                enabled_chains=enabled_chains,
                operator_key_addresses=OperatorKeyRingReader().collect_key_addresses(operator_key_rings),
                webhook_allow_private_hosts=webhook_settings.webhook_allow_private_hosts,
            )
            heartbeat_service = WatcherHeartbeatService(redis_client.client)
            watched_chain_keys = {
                chain.key
                for chain in enabled_chains
                if heartbeat_service.is_watched(
                    chain, monero_sidecar_is_configured=invoice_wiring.monero_sidecar_is_configured
                )
            }
            self.log_idle_chains(invoice_wiring, watched_chain_keys=watched_chain_keys)
            await self.log_operator_account_problems(database, wiring=invoice_wiring)

            async def apply_settlement_outcome_to_invoice(session: AsyncSession, *, operation: OperationValue) -> None:
                readings_service = ChainReadingsService(session, redis=redis_client.client, wiring=invoice_wiring)
                await readings_service.apply_settlement_outcomes([operation])

            async def apply_static_deposit_sweep_outcome(
                session: AsyncSession, *, outcome: StaticDepositSweepOutcome
            ) -> None:
                readings_service = StaticDepositReadingsService(
                    session, redis=redis_client.client, wiring=invoice_wiring
                )
                await readings_service.apply_sweep_outcome(outcome)

            settlement_runner = SettlementRunner(
                apply_settlement_outcome=apply_settlement_outcome_to_invoice,
                apply_static_deposit_sweep_outcome=apply_static_deposit_sweep_outcome,
                session_factory=database.session_factory,
                chains_service=invoice_wiring.chains_service,
                operator_key_rings=operator_key_rings,
                factory_clients=invoice_wiring.factory_clients,
                rpc_clients=invoice_wiring.rpc_clients,
            )
            yield WatcherResources(
                database=database,
                redis_client=redis_client,
                invoice_wiring=invoice_wiring,
                chain_watchers=[
                    ChainWatcherService(
                        chain=chain,
                        rpc_client=invoice_wiring.rpc_clients[chain.key],
                        factory_client=invoice_wiring.factory_clients[chain.key],
                        settlement_runner=settlement_runner,
                        session_factory=database.session_factory,
                        redis=redis_client.client,
                        wiring=invoice_wiring,
                        operator_alert_checks=OperatorAlertChecks(
                            chain=chain,
                            session_factory=database.session_factory,
                            redis=redis_client.client,
                            wiring=invoice_wiring,
                            settlement_runner=settlement_runner,
                            operator_key_maintenance_service=OperatorKeyMaintenanceService(
                                chain=chain,
                                key_addresses=operator_key_rings[chain.key].addresses,
                                session_factory=database.session_factory,
                                rpc_client=invoice_wiring.rpc_clients[chain.key],
                            ),
                        ),
                        deposit_rescan_service=DepositRescanService(
                            chain=chain,
                            session_factory=database.session_factory,
                            redis=redis_client.client,
                            wiring=invoice_wiring,
                        ),
                        static_deposit_scan_service=StaticDepositScanService(
                            chain=chain,
                            session_factory=database.session_factory,
                            redis=redis_client.client,
                            wiring=invoice_wiring,
                        ),
                    )
                    for chain in invoice_wiring.chains_service.evm_chains
                    if chain.key in watched_chain_keys
                ],
                monero_chain_watchers=[
                    MoneroChainWatcherService(
                        chain=chain,
                        session_factory=database.session_factory,
                        redis=redis_client.client,
                        wiring=invoice_wiring,
                    )
                    for chain in invoice_wiring.chains_service.monero_chains
                    if chain.key in watched_chain_keys
                ],
                scheduled_invoice_runner=ScheduledInvoiceRunner(
                    session_factory=database.session_factory, redis=redis_client.client, wiring=invoice_wiring
                ),
            )

    async def run_watcher_loops(self, resources: WatcherResources) -> None:
        """Runs until cancelled. With no chain to watch (say, Monero chains left idle with no sidecar) the schedules' loop
        still runs, so the process stays up rather than exit, which a restart policy would turn into a loop of starts."""
        await ProcessLoopRunner().run_process_loops(
            [
                (
                    resources.scheduled_invoice_runner.create_due_scheduled_invoices,
                    "scheduled_invoices",
                    SCHEDULED_INVOICE_PASS_INTERVAL_SECONDS,
                ),
                *(
                    (
                        chain_watcher.run_tick,
                        f"chain_watcher_{chain_watcher.chain.key}",
                        chain_watcher.chain.poll_interval_seconds,
                    )
                    for chain_watcher in resources.chain_watchers
                ),
                *(
                    (
                        monero_chain_watcher.run_tick,
                        f"monero_chain_watcher_{monero_chain_watcher.chain.key}",
                        monero_chain_watcher.chain.poll_interval_seconds,
                    )
                    for monero_chain_watcher in resources.monero_chain_watchers
                ),
            ]
        )

    async def run_watcher_process(self) -> None:
        async with self.open_watcher_resources() as resources:
            while True:
                async with resources.database.hold_advisory_lock(WATCHER_ADVISORY_LOCK_KEY) as lock_taken:
                    if lock_taken:
                        logger.info(
                            "Watcher process started",
                            chain_keys=[watcher.chain.key for watcher in resources.chain_watchers],
                        )
                        try:
                            await self.run_watcher_loops(resources)
                        finally:
                            logger.info("Watcher process stopped")
                        return
                logger.warning("Another watcher holds the advisory lock; this one idles")
                await asyncio.sleep(LOCK_RETRY_SECONDS)
