from datetime import timedelta

from starlette.exceptions import HTTPException
import typer

from app.lifespan.cli_resources_opener import CliResourcesOpener
from app.payments.accounts.passkey_enrollment_link_service import PasskeyEnrollmentLinkService
from app.shared.api_refusal_reader import ApiRefusalReader


class PasskeyEnrollmentLinkCommand:
    """Runs ``mint-passkey-enrollment-link``, the account recovery path."""

    async def mint_passkey_enrollment_link(self, username: str, *, lifetime: timedelta) -> None:
        try:
            async with (
                CliResourcesOpener().open_cli_database() as resources,
                resources.database.session_factory() as session,
                session.begin(),
            ):
                minted_link = await PasskeyEnrollmentLinkService(
                    session, public_base_url=resources.public_base_url, chains_service=resources.chains_service
                ).mint_passkey_enrollment_link(username, lifetime=lifetime)
        except HTTPException as error:
            typer.echo(f"refused: {ApiRefusalReader().read_api_refusal(error).message}", err=True)
            raise typer.Exit(1) from error
        typer.echo(minted_link.link.get_secret_value())
