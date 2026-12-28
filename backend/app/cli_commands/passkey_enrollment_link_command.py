from datetime import timedelta

import typer

from app.lifespan.composition import open_cli_database
from app.payments.accounts.passkey_enrollment_link_service import PasskeyEnrollmentLinkService
from app.shared.errors import AppError


class PasskeyEnrollmentLinkCommand:
    """Runs ``mint-passkey-enrollment-link``, the account recovery path."""

    async def mint_passkey_enrollment_link(self, username: str, *, lifetime: timedelta) -> None:
        try:
            async with (
                open_cli_database() as database,
                database.session_factory() as session,
                session.begin(),
            ):
                minted_link = await PasskeyEnrollmentLinkService(session).mint_passkey_enrollment_link(
                    username, lifetime=lifetime
                )
        except AppError as error:
            typer.echo(f"refused: {error.message}", err=True)
            raise typer.Exit(1) from error
        typer.echo(minted_link.link.get_secret_value())
