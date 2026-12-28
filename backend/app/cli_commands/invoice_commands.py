from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager

from fastapi import HTTPException
import httpx
from pydantic import JsonValue, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
import typer

from app.lifespan.cli_resources_opener import CLIResourcesOpener
from app.lifespan.resources import CLIInvoiceResources
from app.payments.invoices.chain_readings_service import ChainReadingsService
from app.payments.invoices.deposit_recovery_service import DepositRecoveryService
from app.payments.invoices.models import DepositRecoveryRequest, RecoveredDeposit
from app.payments.invoices.service import InvoiceService
from app.payments.settlements.service import SettlementService
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

LOG_RECORD_ADAPTER = TypeAdapter(dict[str, JsonValue])


class InvoiceCommands:
    """Records the sweeps the operator asks for by hand (the watcher sends them), lists and settles the refunds that
    wait for the owner, records a stray payment so that it is refunded, and finds deposits without a database."""

    @asynccontextmanager
    async def open_transaction(self) -> AsyncGenerator[tuple[AsyncSession, CLIInvoiceResources]]:
        async with (
            CLIResourcesOpener().open_cli_invoice_resources() as resources,
            resources.database.session_factory() as session,
            session.begin(),
        ):
            yield session, resources

    async def sweep_invoice(self, invoice_id: str, *, skipped_asset_symbols: list[str]) -> None:
        async with self.open_transaction() as (session, resources):
            recorded = await InvoiceService(
                session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
            ).sweep_invoice_by_hand(invoice_id, skipped_asset_symbols=skipped_asset_symbols)
        self.print_sweep_outcome(invoice_id, recorded=recorded, skipped_asset_symbols=skipped_asset_symbols)

    async def sweep_static_deposit_address(
        self, static_deposit_address_id: str, *, skipped_asset_symbols: list[str], clears_skipped_tokens: bool
    ) -> None:
        async with self.open_transaction() as (session, resources):
            recorded = await StaticDepositReadingsService(
                session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
            ).sweep_by_hand(
                static_deposit_address_id,
                skipped_asset_symbols=skipped_asset_symbols,
                clears_skipped_tokens=clears_skipped_tokens,
            )
        self.print_sweep_outcome(
            static_deposit_address_id, recorded=recorded, skipped_asset_symbols=skipped_asset_symbols
        )

    def print_sweep_outcome(self, swept_id: str, *, recorded: bool, skipped_asset_symbols: list[str]) -> None:
        if not recorded:
            typer.echo(f"a sweep of {swept_id} is already under way")
            return
        skipped_note = f" without {', '.join(skipped_asset_symbols)}" if skipped_asset_symbols else ""
        typer.echo(f"sweep of {swept_id}{skipped_note} recorded")

    async def list_refunds_needing_owner(self) -> None:
        async with (
            CLIResourcesOpener().open_cli_invoice_resources() as resources,
            resources.database.session_factory() as session,
        ):
            chains_service = resources.invoice_wiring.chains_service
            settlement_service = SettlementService(
                session, operator_key_addresses=resources.invoice_wiring.operator_key_addresses
            )
            for refund in await settlement_service.list_refunds_needing_owner():
                asset = chains_service.get_asset(refund.chain_key, symbol=refund.asset_symbol)
                amount = DecimalAmountFormatter().format_base_units(refund.amount_base_units, decimals=asset.decimals)
                typer.echo(
                    f"{refund.operation_id}\t{refund.status}\t{refund.invoice_id}\t{amount} {refund.asset_symbol} to "
                    f"{refund.recipient_address}"
                    f"\tnonce {refund.nonce} of {refund.operator_address}\t{refund.created_at.isoformat()}"
                )
                for transaction_hash in refund.attempt_transaction_hashes:
                    typer.echo(f"\tattempt {transaction_hash}")

    async def settle_refund_needing_owner(
        self, operation_id: int, *, paid_transaction_hash: str | None, nonce_taking_transaction_hash: str | None
    ) -> None:
        async with self.open_transaction() as (session, resources):
            operation = await ChainReadingsService(
                session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
            ).settle_refund_needing_owner(
                operation_id,
                paid_transaction_hash=paid_transaction_hash,
                nonce_taking_transaction_hash=nonce_taking_transaction_hash,
            )
        typer.echo(f"refund {operation.operation_id} of {operation.invoice_id} is now {operation.status.value}")

    async def record_stray_payment_from_transaction(self, transaction_hash: str, *, chain_key: str) -> None:
        async with self.open_transaction() as (session, resources):
            invoice_ids = await ChainReadingsService(
                session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
            ).record_stray_payment_from_transaction(transaction_hash, chain_key=chain_key)
        typer.echo(f"stray payment recorded on {', '.join(invoice_ids)}; it goes back by itself where the rules allow")

    def read_logged_invoice_creations(self, log_lines: Iterable[str]) -> list[DepositRecoveryRequest]:
        """Every ``invoice_create`` or ``invoice_deposit_derive`` record in ``log_lines`` (``docker logs pay-7331-api``,
        with or without a compose prefix) that names its deposit and destination, first line per invoice id and chain.
        Other lines, and creation lines from before the deposit was logged, are skipped."""
        creations: dict[tuple[str, str], DepositRecoveryRequest] = {}
        for log_line in log_lines:
            if (json_start := log_line.find("{")) < 0:
                continue
            try:
                record = LOG_RECORD_ADAPTER.validate_json(log_line[json_start:])
                if record.get("operation") not in {"invoice_create", "invoice_deposit_derive"}:
                    continue
                creation = DepositRecoveryRequest.model_validate(record)
            except ValidationError:
                continue
            if creation.deposit_address is not None:
                creations.setdefault((creation.invoice_id, creation.chain_key), creation)
        return list(creations.values())

    async def recover_deposits(self, recovery_requests: list[DepositRecoveryRequest]) -> bool:
        """True when every deposit was found and matched its log line. It sends nothing."""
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
                    typer.echo(f"{recovery_request.invoice_id}\t{error}", err=True)
                    all_recovered = False
                except httpx.HTTPError as error:
                    typer.echo(f"{recovery_request.invoice_id}\tthe chain did not answer ({error!r})", err=True)
                    all_recovered = False
                else:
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
