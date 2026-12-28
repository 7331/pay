from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import ApplicationSettings
from app.infrastructure.postgres.client import Database
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.lifespan.operator_key_ring_reader import OperatorKeyRingReader
from app.lifespan.resources import WatcherResources
from app.lifespan.store_opener import StoreOpener
from app.models import (
    ChainNotReadyForWatching,
    MoneroChainsIdle,
    OperatorAccountNotConfigured,
    OperatorAccountNotFound,
)
from app.payments.account_webhooks.configuration import AccountWebhookConfigurationReader
from app.payments.accounts.service import AccountService
from app.payments.chain_watcher.monero_service import MoneroChainWatcherService
from app.payments.chain_watcher.operator_alerts_service import OperatorAlertService
from app.payments.chain_watcher.rescan_service import DepositRescanService
from app.payments.chain_watcher.service import ChainWatcherService
from app.payments.chain_watcher.static_deposit_scan_service import StaticDepositScanService
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.invoice_schedules.runner_service import ScheduledInvoiceRunner
from app.payments.invoices.chain_readings_service import ChainReadingsService
from app.payments.invoices.operator_account_ids_parser import OperatorAccountIdsParser
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.models import SettlementOutcome, StaticDepositSweepOutcome
from app.payments.settlements.operator_key_maintenance_service import OperatorKeyMaintenanceService
from app.payments.settlements.runner_service import SettlementRunner
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService
from app.shared.logging import EventLogger

logger = EventLogger(__name__)

DATABASE_POOL_SIZE = 3


class WatcherResourcesOpener:
    """Opens the watcher process's clients once and wires its chain watchers.

    Startup refuses a schema behind Alembic head, an RPC endpoint serving another chain id, and a chain with a factory
    address but no operator key. A chain with no factory address yet is logged once and not watched (no invoice can exist
    on it: invoice creation refuses with ``factory_not_deployed``). Migrations are a deploy step (the compose ``migrate``
    service).
    """

    async def log_operator_account_problems(
        self, database: Database, *, wiring: InvoiceWiring, operator_account_ids: tuple[int, ...]
    ) -> None:
        """Once at watcher start: a WARNING when ``PAY_OPERATOR_ACCOUNT_IDS`` is empty, and one for each id it lists that
        no account has."""
        if not operator_account_ids:
            logger.emit(OperatorAccountNotConfigured(missing_setting="PAY_OPERATOR_ACCOUNT_IDS"))
            return
        async with database.session_factory() as session:
            account_service = AccountService(
                session, public_base_url=wiring.public_base_url, chains_service=wiring.chains_service
            )
            missing_account_ids = await account_service.list_missing_account_ids(operator_account_ids)
        for missing_account_id in missing_account_ids:
            logger.emit(OperatorAccountNotFound(account_id=missing_account_id, setting="PAY_OPERATOR_ACCOUNT_IDS"))

    @asynccontextmanager
    async def open_watcher_resources(self) -> AsyncGenerator[WatcherResources]:
        async with AsyncExitStack() as exit_stack:
            application_settings = ApplicationSettings()
            database, redis_client = await StoreOpener().open_stores(
                exit_stack,
                application_settings=application_settings,
                application_name="pay-watcher",
                pool_size=DATABASE_POOL_SIZE,
            )
            enabled_chains = EnabledChainsReader().read_enabled_chains()
            operator_key_rings = OperatorKeyRingReader().read_operator_key_rings(enabled_chains)
            webhook_switches = AccountWebhookConfigurationReader().read_local_fork_webhook_switches(enabled_chains)
            invoice_wiring = await InvoiceWiringOpener().open_invoice_wiring(
                exit_stack,
                enabled_chains=enabled_chains,
                operator_key_addresses=OperatorKeyRingReader().collect_key_addresses(operator_key_rings),
                webhook_allow_private_hosts=webhook_switches.allow_private_hosts,
                application_settings=application_settings,
            )
            watched_chains = []
            for chain in invoice_wiring.chains_service.evm_chains:
                if chain.key not in invoice_wiring.factory_clients:
                    logger.emit(
                        ChainNotReadyForWatching(
                            chain_key=chain.key, missing_setting=f"PAY_FACTORY_ADDRESS_{chain.key.upper()}"
                        ),
                    )
                    continue
                if chain.key not in operator_key_rings:
                    raise RuntimeError(
                        f"PAY_OPERATOR_PRIVATE_KEY_{chain.key.upper()} is not set; the watcher signs sweeps"
                    )
                watched_chains.append(chain)

            monero_watched_chains = invoice_wiring.chains_service.monero_chains
            if monero_watched_chains and not invoice_wiring.monero_sidecar_is_configured:
                logger.emit(
                    MoneroChainsIdle(
                        chain_keys=[chain.key for chain in monero_watched_chains],
                        missing_setting="PAY_MONERO_SIDECAR_URL",
                    ),
                )
                monero_watched_chains = []
            await self.log_operator_account_problems(
                database,
                wiring=invoice_wiring,
                operator_account_ids=OperatorAccountIdsParser().parse_operator_account_ids(
                    invoice_wiring.invoice_settings.operator_account_ids_text
                ),
            )

            async def apply_settlement_outcome_to_invoice(session: AsyncSession, *, outcome: SettlementOutcome) -> None:
                readings_service = ChainReadingsService(session, redis=redis_client.client, wiring=invoice_wiring)
                await readings_service.apply_settlement_outcomes([outcome])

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
                        operator_alert_service=OperatorAlertService(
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
                    for chain in watched_chains
                ],
                monero_chain_watchers=[
                    MoneroChainWatcherService(
                        chain=chain,
                        session_factory=database.session_factory,
                        redis=redis_client.client,
                        wiring=invoice_wiring,
                    )
                    for chain in monero_watched_chains
                ],
                scheduled_invoice_runner=ScheduledInvoiceRunner(
                    session_factory=database.session_factory, redis=redis_client.client, wiring=invoice_wiring
                ),
            )
