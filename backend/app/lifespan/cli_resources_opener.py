from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from app.config import ApplicationConfigurationReader
from app.infrastructure.postgres.client import Database
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.lifespan.operator_key_ring_reader import OperatorKeyRingReader
from app.lifespan.resources import CLIDatabaseResources, CLIInvoiceResources
from app.lifespan.store_opener import StoreOpener
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.service import ChainsService
from app.payments.invoices.wiring import InvoiceWiring

DATABASE_POOL_SIZE = 1


class CLIResourcesOpener:
    """Opens what one CLI command needs, and no more. No command checks a callback URL, so none reads the fork e2e's
    private hosts switch."""

    async def open_invoice_wiring(
        self, exit_stack: AsyncExitStack, *, invoice_wiring_opener: InvoiceWiringOpener
    ) -> InvoiceWiring:
        enabled_chains = EnabledChainsReader().read_enabled_chains()
        operator_key_rings = OperatorKeyRingReader().read_operator_key_rings(enabled_chains)
        return await invoice_wiring_opener.open_invoice_wiring(
            exit_stack,
            enabled_chains=enabled_chains,
            operator_key_addresses=OperatorKeyRingReader().collect_key_addresses(operator_key_rings),
            webhook_allow_private_hosts=False,
        )

    @asynccontextmanager
    async def open_cli_invoice_resources(self) -> AsyncGenerator[CLIInvoiceResources]:
        application_settings = ApplicationConfigurationReader().read_application_settings()
        invoice_wiring_opener = InvoiceWiringOpener(application_settings=application_settings)
        async with AsyncExitStack() as exit_stack:
            database, redis_client = await StoreOpener().open_stores(
                exit_stack,
                application_settings=application_settings,
                application_name="pay-cli",
                pool_size=DATABASE_POOL_SIZE,
            )
            yield CLIInvoiceResources(
                database=database,
                redis_client=redis_client,
                invoice_wiring=await self.open_invoice_wiring(exit_stack, invoice_wiring_opener=invoice_wiring_opener),
            )

    @asynccontextmanager
    async def open_cli_database(self) -> AsyncGenerator[CLIDatabaseResources]:
        """Postgres alone, with no Redis or RPC: ``record-operator-alert`` must work while either is down."""
        application_settings = ApplicationConfigurationReader().read_application_settings()
        chains_service = ChainsService(chains=EnabledChainsReader().read_enabled_chains())
        database = Database(
            application_settings.database_url,
            application_name="pay-cli",
            pool_size=DATABASE_POOL_SIZE,
        )
        try:
            await database.assert_at_head()
            yield CLIDatabaseResources(
                database=database,
                public_base_url=application_settings.public_base_url,
                chains_service=chains_service,
            )
        finally:
            await database.close()

    @asynccontextmanager
    async def open_cli_chain_resources(self) -> AsyncGenerator[InvoiceWiring]:
        """The invoice wiring alone, with no Postgres or Redis: ``recover-deposit`` runs when the database is lost."""
        invoice_wiring_opener = InvoiceWiringOpener(
            application_settings=ApplicationConfigurationReader().read_application_settings()
        )
        async with AsyncExitStack() as exit_stack:
            yield await self.open_invoice_wiring(exit_stack, invoice_wiring_opener=invoice_wiring_opener)
