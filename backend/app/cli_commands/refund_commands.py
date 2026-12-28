from starlette.exceptions import HTTPException
import typer

from app.infrastructure.evm_rpc_api.failure_reader import EvmRpcFailureReader
from app.lifespan.cli_resources_opener import CliResourcesOpener
from app.payments.invoices.chain_readings_service import ChainReadingsService
from app.payments.settlements.service import SettlementService
from app.shared.api_refusal_reader import ApiRefusalReader
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class RefundCommands:
    """Lists and settles the refunds that wait for the owner, and records a stray payment so that it is refunded."""

    async def list_refunds_needing_owner(self) -> None:
        async with (
            CliResourcesOpener().open_cli_invoice_resources() as resources,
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
        try:
            async with (
                CliResourcesOpener().open_cli_invoice_resources() as resources,
                resources.database.session_factory() as session,
                session.begin(),
            ):
                readings_service = ChainReadingsService(
                    session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
                )
                operation = await readings_service.settle_refund_needing_owner(
                    operation_id,
                    paid_transaction_hash=paid_transaction_hash,
                    nonce_taking_transaction_hash=nonce_taking_transaction_hash,
                )
        except HTTPException as error:
            typer.echo(f"refused: {ApiRefusalReader().read_api_refusal(error).message}", err=True)
            raise typer.Exit(1) from error
        except ConnectionError as error:
            failure = EvmRpcFailureReader().find_unavailable_failure(error)
            if failure is None:
                raise
            typer.echo(
                f"refused: the chain did not answer ({failure.message}); nothing changed, try again in a minute",
                err=True,
            )
            raise typer.Exit(1) from error
        typer.echo(f"refund {operation.operation_id} of {operation.invoice_id} is now {operation.status.value}")

    async def record_stray_payment_from_transaction(self, transaction_hash: str, *, chain_key: str) -> None:
        """Thin wrapper over ``ChainReadingsService.record_stray_payment_from_transaction`` (INC-001)."""
        try:
            async with (
                CliResourcesOpener().open_cli_invoice_resources() as resources,
                resources.database.session_factory() as session,
                session.begin(),
            ):
                readings_service = ChainReadingsService(
                    session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
                )
                invoice_ids = await readings_service.record_stray_payment_from_transaction(
                    transaction_hash, chain_key=chain_key
                )
        except HTTPException as error:
            typer.echo(f"refused: {ApiRefusalReader().read_api_refusal(error).message}", err=True)
            raise typer.Exit(1) from error
        except ConnectionError as error:
            failure = EvmRpcFailureReader().find_unavailable_failure(error)
            if failure is None:
                raise
            typer.echo(
                f"refused: the chain did not answer ({failure.message}); nothing changed, try again in a minute",
                err=True,
            )
            raise typer.Exit(1) from error
        typer.echo(f"stray payment recorded on {', '.join(invoice_ids)}; it goes back by itself where the rules allow")
