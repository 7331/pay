from collections.abc import Iterable

from fastapi import HTTPException
import httpx
from pydantic import JsonValue, TypeAdapter, ValidationError
import typer

from app.lifespan.cli_resources_opener import CLIResourcesOpener
from app.payments.invoices.deposit_recovery_service import DepositRecoveryService
from app.payments.invoices.models import DepositRecoveryRequest, RecoveredDeposit
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

LOG_RECORD_ADAPTER = TypeAdapter(dict[str, JsonValue])


class DepositRecoveryCommand:
    """Runs ``recover-deposit``: finds deposits without a database and prints how to sweep them. It sends nothing."""

    def read_logged_invoice_creations(self, log_lines: Iterable[str]) -> list[DepositRecoveryRequest]:
        """Every ``invoice_create`` or ``invoice_deposit_derive`` record in ``log_lines`` (``docker logs pay-7331-api``,
        with or without a compose prefix) that names its deposit and destination, first line per invoice id and chain.
        Other lines, and creation lines from before the deposit was logged, are skipped."""
        creations: dict[tuple[str, str], DepositRecoveryRequest] = {}
        for log_line in log_lines:
            json_start = log_line.find("{")
            if json_start < 0:
                continue
            try:
                record = LOG_RECORD_ADAPTER.validate_json(log_line[json_start:])
            except ValidationError:
                continue
            if record.get("operation") not in {"invoice_create", "invoice_deposit_derive"}:
                continue
            try:
                creation = DepositRecoveryRequest.model_validate(record)
            except ValidationError:
                continue
            if creation.deposit_address is None:
                continue
            creations.setdefault((creation.invoice_id, creation.chain_key), creation)
        return list(creations.values())

    async def recover_deposits(self, recovery_requests: list[DepositRecoveryRequest]) -> bool:
        """True when every deposit was found and matched its log line."""
        all_recovered = True
        async with CLIResourcesOpener().open_cli_chain_resources() as invoice_wiring:
            recovery_service = DepositRecoveryService(invoice_wiring)
            for recovery_request in recovery_requests:
                try:
                    recovered_deposit = await recovery_service.recover_deposit(
                        recovery_request.invoice_id,
                        destination_address=recovery_request.destination_address,
                        chain_key=recovery_request.chain_key,
                        logged_deposit_address=recovery_request.deposit_address,
                    )
                except (HTTPException, ValueError) as error:
                    typer.echo(
                        f"{recovery_request.invoice_id}\trefused: {error}",
                        err=True,
                    )
                    all_recovered = False
                    continue
                except httpx.HTTPError as error:
                    typer.echo(f"{recovery_request.invoice_id}\tthe chain did not answer ({error!r})", err=True)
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
        if recovered_deposit.logged_deposit_address not in {None, recovered_deposit.deposit_address}:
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
