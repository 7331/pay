import typer

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.lifespan.resources import CLIInvoiceResources
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.models import OperatorKeyReport
from app.payments.settlements.operator_key_maintenance_service import OperatorKeyMaintenanceService


class OperatorKeyReportReader:
    """The watcher's look at a chain's keys and treasury, nothing written (``operator list-keys`` and ``reconcile``)."""

    async def read_report(self, resources: CLIInvoiceResources, *, chain: EVMChainConfiguration) -> OperatorKeyReport:
        key_addresses = resources.invoice_wiring.operator_key_addresses.get(chain.key)
        if key_addresses is None:
            raise typer.BadParameter(
                f"PAY_OPERATOR_PRIVATE_KEY_{chain.key.upper()} is not set here: run the CLI in the watcher container",
                param_hint="--chain",
            )
        maintenance_service = OperatorKeyMaintenanceService(
            chain=chain,
            key_addresses=key_addresses,
            session_factory=resources.database.session_factory,
            rpc_client=resources.invoice_wiring.rpc_clients[chain.key],
        )

        async def read(endpoint: EVMRPCEndpoint) -> OperatorKeyReport:
            return await maintenance_service.build_report(endpoint, block_heads=await endpoint.read_block_heads())

        return await resources.invoice_wiring.rpc_clients[chain.key].call_with_failover(read)
