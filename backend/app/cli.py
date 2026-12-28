"""The operator's commands, ``python -m app.cli`` in the watcher container; ``--help`` lists them."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
import re
from typing import Annotated

from fastapi import HTTPException
import httpx
from pydantic import SecretStr
import typer
import uvloop

from app.cli_commands.coin_logo_downloader import CoinLogoDownloader
from app.cli_commands.command_argument_reader import CommandArgumentReader
from app.cli_commands.invoice_commands import InvoiceCommands
from app.cli_commands.operator_key_commands import OperatorKeyCommands
from app.cli_commands.reconciliation_command import ReconciliationCommand
from app.cli_commands.treasury_commands import TreasuryCommands
from app.config import LoggingSettings
from app.lifespan.cli_resources_opener import CLIResourcesOpener
from app.payments.accounts.account_passkey_service import AccountPasskeyService
from app.payments.accounts.service import AccountService
from app.payments.chain_watcher.enums import HostOperatorAlertKind, OperatorAlertOutcome
from app.payments.chain_watcher.operator_alert_recorder import (
    HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER,
    OperatorAlertRecorder,
)
from app.payments.invoices.configuration import InvoiceConfigurationReader
from app.payments.invoices.models import DepositRecoveryRequest
from app.payments.settlements.models import ReconciliationFinding
from app.shared.logging_configurator import LoggingConfigurator

cli_application = typer.Typer(no_args_is_help=True, add_completion=False)
refunds_application = typer.Typer(no_args_is_help=True, help="Refunds that wait for the owner (needs_owner).")
operator_keys_application = typer.Typer(
    no_args_is_help=True,
    help="The operator keys: refund key and sweeper pool (list, retire, unfreeze, fill abandoned nonces).",
)
treasury_application = typer.Typer(no_args_is_help=True, help="The treasury Safe that tops up the operator keys.")
cli_application.add_typer(refunds_application, name="refunds")
cli_application.add_typer(operator_keys_application, name="operator")
cli_application.add_typer(treasury_application, name="treasury")
TRANSACTION_HASH_PATTERN = r"^0x[0-9a-fA-F]{64}$"
# systemd's $MONITOR_SERVICE_RESULT / $SERVICE_RESULT, $..._EXIT_CODE and $..._EXIT_STATUS words, e.g.
# "result=exit-code code=exited status=1" (https://github.com/systemd/systemd/blob/main/man/systemd.exec.xml).
HOST_OPERATOR_ALERT_DETAIL_PATTERN = r"^[A-Za-z0-9=._:-]+( [A-Za-z0-9=._:-]+)*$"
HOST_OPERATOR_ALERT_DETAIL_MAXIMUM_LENGTH = 120

# Fixed for each kind, so nothing secret from the host reaches the operator's activity page.
HOST_OPERATOR_ALERT_MESSAGES: dict[HostOperatorAlertKind, str] = {
    HostOperatorAlertKind.BACKUP_FAILED: "The hourly Postgres backup did not complete, so the newest dump or the WAL "
    "archive check is not proven in R2. On the host: `journalctl -u pay-7331-backup` says why; "
    "/var/lib/pay-7331/backup-failed stays until a backup succeeds.",
    HostOperatorAlertKind.BACKUP_RESTORE_DRILL_FAILED: "The weekly backup restore drill did not pass: the newest "
    "backup may not restore. On the host: `journalctl -u pay-7331-backup-verify` says why; "
    "/var/lib/pay-7331/backup-verify-failed stays until a drill passes.",
}


@contextmanager
def printed_errors(*, tells_chain_errors: bool = False) -> Generator[None]:
    """What is wrong as one line on stderr and exit code 1, in place of a traceback. ``tells_chain_errors`` is for the
    commands that change nothing when the chain does not answer."""
    try:
        yield
    except (HTTPException, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    except httpx.HTTPError as error:
        if not tells_chain_errors:
            raise
        typer.echo(f"the chain did not answer ({error!r}); nothing changed, try again in a minute", err=True)
        raise typer.Exit(1) from error


def read_transaction_hash(transaction_hash: str | None) -> str | None:
    if transaction_hash is None:
        return None
    if not re.fullmatch(TRANSACTION_HASH_PATTERN, transaction_hash):
        raise typer.BadParameter("a transaction hash is 0x and 64 hex digits")
    return transaction_hash.lower()


@cli_application.command("download-coin-logos")
def download_coin_logos_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Write each configured asset's logo to frontend/public/coin_logos/ from CoinGecko's token list (by hand)."""
    with printed_errors():
        CoinLogoDownloader().download_coin_logos(chain)


@cli_application.command("recover-deposit")
def recover_deposit_command(
    invoice_id: Annotated[str | None, typer.Option(help="inv_...", show_default=False)] = None,
    destination: Annotated[
        str | None, typer.Option(help="The invoice's destination address.", show_default=False)
    ] = None,
    chain: Annotated[
        str | None, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.", show_default="polygon")
    ] = None,
    from_log: Annotated[
        typer.FileText | None,
        typer.Option(help="The API's JSON log (docker logs pay-7331-api), - for stdin.", show_default=False),
    ] = None,
) -> None:
    """Find a deposit from its invoice id, destination and PAY_INVOICE_SALT_SEED; print its balances and the sweep
    call. Read-only, no database."""
    if from_log is not None:
        if invoice_id is not None or destination is not None or chain is not None:
            raise typer.BadParameter(
                "give either --from-log or --invoice-id with --destination and --chain", param_hint="--from-log"
            )
        if not (recovery_requests := InvoiceCommands().read_logged_invoice_creations(from_log)):
            typer.echo("no invoice_create line naming a deposit address in that log", err=True)
            raise typer.Exit(1)
    elif invoice_id is not None and destination is not None:
        recovery_requests = [
            DepositRecoveryRequest(invoice_id=invoice_id, chain_key=chain or "polygon", destination_address=destination)
        ]
    else:
        raise typer.BadParameter("give --invoice-id and --destination, or --from-log", param_hint="--invoice-id")
    if not uvloop.run(InvoiceCommands().recover_deposits(recovery_requests)):
        raise typer.Exit(1)


@cli_application.command("sweep-invoice")
def sweep_invoice_command(
    invoice_id: Annotated[str, typer.Argument(help="inv_...")],
    skip_token: Annotated[
        list[str],
        typer.Option(
            default_factory=list,
            show_default=False,
            help="A configured token to leave out, e.g. a frozen USDC (repeatable); the native coin always moves.",
        ),
    ],
) -> None:
    """Clear ``sweep_blocked`` and record a sweep of the invoice's deposit, without the ``--skip-token`` ones."""
    with printed_errors():
        uvloop.run(InvoiceCommands().sweep_invoice(invoice_id, skipped_asset_symbols=skip_token))


@cli_application.command("sweep-static-deposit-address")
def sweep_static_deposit_address_command(
    static_deposit_address_id: Annotated[str, typer.Argument(help="sda_...")],
    skip_token: Annotated[
        list[str],
        typer.Option(
            default_factory=list,
            show_default=False,
            help="A configured token to leave out, e.g. a frozen USDC (repeatable); kept for every later sweep of "
            "the address. The native coin always moves.",
        ),
    ],
    clear_skipped_tokens: Annotated[
        bool, typer.Option(help="Forget the tokens earlier --skip-token runs left out, before adding these.")
    ] = False,
) -> None:
    """Clear a static deposit address's ``sweep_blocked`` and record a sweep, without its skipped tokens."""
    with printed_errors():
        uvloop.run(
            InvoiceCommands().sweep_static_deposit_address(
                static_deposit_address_id,
                skipped_asset_symbols=skip_token,
                clears_skipped_tokens=clear_skipped_tokens,
            )
        )


@cli_application.command("record-stray-payment-from-transaction")
def record_stray_payment_from_transaction_command(
    transaction_hash: Annotated[
        str,
        typer.Argument(help="A final transaction that sent another coin to a deposit.", callback=read_transaction_hash),
    ],
    chain: Annotated[str, typer.Option(help="The chain key in chains.toml.")] = "polygon",
) -> None:
    """Record money in a coin an invoice did not ask for from its transaction, so it goes back by itself."""
    with printed_errors(tells_chain_errors=True):
        uvloop.run(InvoiceCommands().record_stray_payment_from_transaction(transaction_hash, chain_key=chain))


@refunds_application.command("list-needing-owner")
def list_refunds_needing_owner_command() -> None:
    uvloop.run(InvoiceCommands().list_refunds_needing_owner())


@refunds_application.command("mark-paid")
def mark_refund_paid_command(
    operation_id: Annotated[int, typer.Argument(help="The id `refunds list-needing-owner` shows.")],
    transaction_hash: Annotated[
        str,
        typer.Option(
            help="The finalized transaction that paid the recipient.",
            callback=read_transaction_hash,
            show_default=False,
        ),
    ],
) -> None:
    with printed_errors(tells_chain_errors=True):
        uvloop.run(
            InvoiceCommands().settle_refund_needing_owner(
                operation_id, paid_transaction_hash=transaction_hash, nonce_taking_transaction_hash=None
            )
        )


@refunds_application.command("mark-unpaid")
def mark_refund_unpaid_command(
    operation_id: Annotated[int, typer.Argument(help="The id `refunds list-needing-owner` shows.")],
    nonce_taken_by: Annotated[
        str | None,
        typer.Option(
            help="The finalized operator transaction, none of the listed attempts, that used the refund's nonce. "
            "Required once the refund signed an attempt; a waiting_for_float refund with no attempt takes none.",
            callback=read_transaction_hash,
            show_default=False,
        ),
    ] = None,
) -> None:
    """Mark a refund failed, freeing its reserved amount, once another transaction provably took its nonce."""
    with printed_errors(tells_chain_errors=True):
        uvloop.run(
            InvoiceCommands().settle_refund_needing_owner(
                operation_id, paid_transaction_hash=None, nonce_taking_transaction_hash=nonce_taken_by
            )
        )


async def mint_passkey_enrollment_link(username: str, *, lifetime: timedelta) -> SecretStr:
    async with (
        CLIResourcesOpener().open_cli_database() as resources,
        resources.database.session_factory() as session,
        session.begin(),
    ):
        account_service = AccountService(
            session, public_base_url=resources.public_base_url, chains_service=resources.chains_service
        )
        return await AccountPasskeyService(account_service).mint_passkey_enrollment_link(username, lifetime=lifetime)


@cli_application.command("mint-passkey-enrollment-link")
def mint_passkey_enrollment_link_command(
    username: Annotated[str, typer.Argument(help="The account's username.")],
    expires_minutes: Annotated[int, typer.Option(min=1, max=1440, help="How long the link works.")] = 15,
) -> None:
    """Print a one-time link that adds a passkey to the account without signing in (account recovery)."""
    with printed_errors():
        link = uvloop.run(mint_passkey_enrollment_link(username, lifetime=timedelta(minutes=expires_minutes)))
    typer.echo(link.get_secret_value())


@cli_application.command("reconcile")
def reconcile_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Read-only check of everything that needs the operator; exit 1 when anything does."""
    CommandArgumentReader().get_enabled_chain(chain)
    if not uvloop.run(ReconciliationCommand().reconcile(chain)):
        raise typer.Exit(1)


async def record_host_operator_alert(kind: HostOperatorAlertKind, *, detail: str | None) -> bool:
    """Record the alert, with Postgres only; False when no operator account exists to record it on."""
    message = HOST_OPERATOR_ALERT_MESSAGES[kind]
    finding = ReconciliationFinding(
        problem_key=kind.value,
        alert_kind=kind.value,
        message=f"{message} ({detail})" if detail else message,
        columns={"kind": kind.value},
    )
    invoice_settings = InvoiceConfigurationReader().read_invoice_settings()
    async with CLIResourcesOpener().open_cli_database() as resources:
        outcome = await OperatorAlertRecorder(
            session_factory=resources.database.session_factory,
            invoice_settings=invoice_settings,
            public_base_url=resources.public_base_url,
            chains_service=resources.chains_service,
        ).record_new_findings(
            [finding], chain_key=None, problem_cleared_after=HOST_OPERATOR_ALERT_PROBLEM_CLEARED_AFTER
        )
    if outcome == OperatorAlertOutcome.NOTHING_DUE:
        typer.echo(f"{kind.value}: already alerted and still open, no reminder due")
        return True
    if outcome == OperatorAlertOutcome.LOGGED_ONLY:
        typer.echo(
            f"{kind.value}: logged only, PAY_OPERATOR_ACCOUNT_IDS is empty or its first id names no account", err=True
        )
        return False
    typer.echo(f"{kind.value}: operator.alert recorded on the operator account")
    return True


@cli_application.command("record-operator-alert")
def record_operator_alert_command(
    kind: Annotated[HostOperatorAlertKind, typer.Option(help="What failed on the host.")],
    detail: Annotated[
        str | None, typer.Option(help='systemd\'s result words, e.g. "result=exit-code status=1"; no free text.')
    ] = None,
) -> None:
    """Record an operator.alert from the host (its backup units): once per problem, then at the reminder cadence."""
    if detail is not None and (
        len(detail) > HOST_OPERATOR_ALERT_DETAIL_MAXIMUM_LENGTH
        or not re.fullmatch(HOST_OPERATOR_ALERT_DETAIL_PATTERN, detail)
    ):
        raise typer.BadParameter(
            f"space-separated key=value words of letters, digits and =._:-, at most "
            f"{HOST_OPERATOR_ALERT_DETAIL_MAXIMUM_LENGTH} characters",
            param_hint="--detail",
        )
    if not uvloop.run(record_host_operator_alert(kind, detail=detail)):
        raise typer.Exit(1)


@operator_keys_application.command("list-keys")
def list_keys_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Every operator key of the chain with its state, balances and allowances; exit 1 when one needs the operator."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    if not uvloop.run(OperatorKeyCommands().list_keys(chain)):
        raise typer.Exit(1)


@operator_keys_application.command("retire-key")
def retire_key_command(
    address: Annotated[str, typer.Option(help="The key's address (never its private key).")],
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """No new work for the key; what it holds goes back to the configured treasury Safe."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    with printed_errors():
        uvloop.run(
            OperatorKeyCommands().retire_key(
                chain, operator_address=CommandArgumentReader().read_checksum_address(address, option_name="--address")
            )
        )


@operator_keys_application.command("unfreeze-key")
def unfreeze_key_command(
    address: Annotated[str, typer.Option(help="The key's address (never its private key).")],
    reason: Annotated[str, typer.Option(help="Why the use outside pay-7331 was the owner's own; kept on the key.")],
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Active again after a freeze, only when that use was the owner's own."""
    if not reason.strip():
        raise typer.BadParameter("say why", param_hint="--reason")
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    with printed_errors():
        uvloop.run(
            OperatorKeyCommands().unfreeze_key(
                chain,
                operator_address=CommandArgumentReader().read_checksum_address(address, option_name="--address"),
                reason=reason,
            )
        )


@operator_keys_application.command("fill-abandoned-nonces")
def fill_abandoned_nonces_command(
    address: Annotated[str, typer.Option(help="The key's address (never its private key).")],
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Use each nonce a frozen key was handed but never used, with a 0-value transfer to itself; exit 1 when not all
    of them mined in time."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    if not uvloop.run(
        OperatorKeyCommands().fill_abandoned_nonces(
            chain, operator_address=CommandArgumentReader().read_checksum_address(address, option_name="--address")
        )
    ):
        raise typer.Exit(1)


@treasury_application.command("create-safe")
def create_safe_command(
    owner_address: Annotated[str, typer.Option(help="The Safe's one owner (threshold 1), e.g. a hardware wallet.")],
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Create the treasury Safe (the watcher sends it from the refund key); prints its address."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    with printed_errors():
        uvloop.run(
            TreasuryCommands().create_safe(
                chain,
                owner_address=CommandArgumentReader().read_checksum_address(
                    owner_address, option_name="--owner-address"
                ),
            )
        )


@treasury_application.command("setup-transactions")
def setup_transactions_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """The setup still missing, as a Safe Transaction Builder batch file on stdout."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    with printed_errors():
        uvloop.run(TreasuryCommands().print_setup_transactions(chain))


@treasury_application.command("execute-setup")
def execute_setup_command(
    owner_key_environment_variable: Annotated[
        str, typer.Option(help="The environment variable holding the owner's private key (never the key itself).")
    ],
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Send the setup batch with the owner's key. Fork e2e and test Safes only: a Safe holding real money is set up
    in the Safe app from ``setup-transactions``, its owner key never on this host."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    owner_private_key = TreasuryCommands().read_owner_private_key(owner_key_environment_variable)
    with printed_errors():
        succeeded = uvloop.run(TreasuryCommands().execute_setup(chain, owner_private_key=owner_private_key))
    if not succeeded:
        raise typer.Exit(1)


@treasury_application.command("status")
def status_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """The Safe's owners, module, delegates and balances and each key's allowance; exit 1 when something is missing."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    with printed_errors():
        healthy = uvloop.run(TreasuryCommands().print_status(chain))
    if not healthy:
        raise typer.Exit(1)


if __name__ == "__main__":
    LoggingConfigurator().configure_logging(LoggingSettings().log_level)
    cli_application()
