from starlette.exceptions import HTTPException
import typer

from app.infrastructure.evm_rpc_api.failure_reader import EvmRpcFailureReader
from app.lifespan.cli_resources_opener import CliResourcesOpener
from app.payments.invoices.deposit_recovery_service import DepositRecoveryService
from app.payments.invoices.models import DepositRecoveryRequest, RecoveredDeposit
from app.payments.invoices.recovered_deposit_facts_service import RecoveredDepositFactsService
from app.shared.api_refusal_reader import ApiRefusalReader
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class DepositRecoveryCommand:
    """Runs ``recover-deposit``: finds deposits without a database and prints how to sweep them. It sends nothing."""

    async def recover_deposits(self, recovery_requests: list[DepositRecoveryRequest]) -> bool:
        """True when every deposit was found and matched its log line."""
        all_recovered = True
        async with CliResourcesOpener().open_cli_chain_resources() as invoice_wiring:
            recovery_service = DepositRecoveryService(invoice_wiring)
            for recovery_request in recovery_requests:
                try:
                    recovered_deposit = await recovery_service.recover_deposit(
                        recovery_request.invoice_id,
                        destination_address=recovery_request.destination_address,
                        chain_key=recovery_request.chain_key,
                        logged_deposit_address=recovery_request.deposit_address,
                    )
                except HTTPException as error:
                    typer.echo(
                        f"{recovery_request.invoice_id}\trefused: {ApiRefusalReader().read_api_refusal(error).message}",
                        err=True,
                    )
                    all_recovered = False
                    continue
                except ConnectionError as error:
                    failure = EvmRpcFailureReader().find_unavailable_failure(error)
                    if failure is None:
                        raise
                    typer.echo(f"{recovery_request.invoice_id}\tthe chain did not answer ({failure.message})", err=True)
                    all_recovered = False
                    continue
                all_recovered = self.print_recovered_deposit(recovered_deposit) and all_recovered
        return all_recovered

    def print_recovered_deposit(self, recovered_deposit: RecoveredDeposit) -> bool:
        """Print what was found; False when the predicted address is not the one the log named."""
        typer.echo(
            f"{recovered_deposit.invoice_id}\t{recovered_deposit.chain_key}\tdeposit {recovered_deposit.deposit_address}"
            f"\tdestination {recovered_deposit.destination_address}"
        )
        if not RecoveredDepositFactsService().matches_logged_deposit_address(recovered_deposit):
            typer.echo(
                f"\tMISMATCH: the log names {recovered_deposit.logged_deposit_address}; another PAY_INVOICE_SALT_SEED, "
                "or an invoice made before the seed (its salt is only in Postgres and the backups)"
            )
            return False
        for balance in recovered_deposit.balances:
            amount = (
                "unreadable"
                if balance.balance_base_units is None
                else DecimalAmountFormatter().format_base_units(balance.balance_base_units, decimals=balance.decimals)
            )
            typer.echo(f"\tbalance\t{balance.asset_symbol}\t{amount}")
        if not any(balance.balance_base_units for balance in recovered_deposit.balances):
            typer.echo("\tnothing to sweep")
            return True
        token_list = ",".join(recovered_deposit.sweep_token_addresses)
        typer.echo(f"\tsweep to\t{recovered_deposit.factory_address}")
        typer.echo(f"\tsweep data\t0x{recovered_deposit.sweep_call_data.hex()}")
        typer.echo(
            f"\tsweep with\tcast send {recovered_deposit.factory_address} "
            f"'sweepToDestination(bytes32,address,address[])' 0x{recovered_deposit.invoice_salt.hex()} "
            f"{recovered_deposit.destination_address} '[{token_list}]' --rpc-url <rpc-url> --account <keystore-account>"
        )
        return True
