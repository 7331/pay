from starlette.exceptions import HTTPException
import typer

from app.lifespan.cli_resources_opener import CliResourcesOpener
from app.payments.invoices.service import InvoiceService
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService
from app.shared.api_refusal_reader import ApiRefusalReader


class SweepCommands:
    """Records the sweeps the operator asks for by hand; the watcher sends them."""

    async def sweep_invoice(self, invoice_id: str, *, skipped_asset_symbols: list[str]) -> None:
        try:
            async with (
                CliResourcesOpener().open_cli_invoice_resources() as resources,
                resources.database.session_factory() as session,
                session.begin(),
            ):
                invoice_service = InvoiceService(
                    session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
                )
                recorded = await invoice_service.sweep_invoice_by_hand(
                    invoice_id, skipped_asset_symbols=skipped_asset_symbols
                )
        except HTTPException as error:
            typer.echo(f"refused: {ApiRefusalReader().read_api_refusal(error).message}", err=True)
            raise typer.Exit(1) from error
        self.print_outcome(invoice_id, recorded=recorded, skipped_asset_symbols=skipped_asset_symbols)

    async def sweep_static_deposit_address(
        self, static_deposit_address_id: str, *, skipped_asset_symbols: list[str], clears_skipped_tokens: bool
    ) -> None:
        try:
            async with (
                CliResourcesOpener().open_cli_invoice_resources() as resources,
                resources.database.session_factory() as session,
                session.begin(),
            ):
                readings_service = StaticDepositReadingsService(
                    session, redis=resources.redis_client.client, wiring=resources.invoice_wiring
                )
                recorded = await readings_service.sweep_by_hand(
                    static_deposit_address_id,
                    skipped_asset_symbols=skipped_asset_symbols,
                    clears_skipped_tokens=clears_skipped_tokens,
                )
        except HTTPException as error:
            typer.echo(f"refused: {ApiRefusalReader().read_api_refusal(error).message}", err=True)
            raise typer.Exit(1) from error
        self.print_outcome(static_deposit_address_id, recorded=recorded, skipped_asset_symbols=skipped_asset_symbols)

    def print_outcome(self, swept_id: str, *, recorded: bool, skipped_asset_symbols: list[str]) -> None:
        if not recorded:
            typer.echo(f"a sweep of {swept_id} is already under way")
            return
        skipped_note = f" without {', '.join(skipped_asset_symbols)}" if skipped_asset_symbols else ""
        typer.echo(f"sweep of {swept_id}{skipped_note} recorded")
