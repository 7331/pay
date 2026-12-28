"""The operator CLI: ``python -m app.cli`` (PLAN.md section 2).

- ``sweep-invoice <invoice id> [--skip-token USDC ...]``: clears ``sweep_blocked`` and records a sweep the watcher
  sends. ``--skip-token`` (a configured token's symbol, repeatable) leaves that token out even when the deposit holds
  it: one token whose transfer reverts (USDC blacklists the deposit or the destination, or is paused) reverts the
  whole ``forwardAll``, native coin and every other token included, so the owner sweeps the rest without it. The
  native coin is always forwarded and cannot be skipped. The skipped token stays in the deposit and the next sweep
  that lists it fails again (``sweep_blocked``), so ``reconcile`` keeps showing it until it moves (2026-10-13).
- ``sweep-static-deposit-address <sda_...> [--skip-token USDC ...] [--clear-skipped-tokens]``: the same for a
  static deposit address whose sweep failed (``sweep_blocked``; PLAN.md section 17). Its ``--skip-token`` coins are
  kept on the address, so its later automatic sweeps leave them out too; ``--clear-skipped-tokens`` forgets them.
- ``refunds list-needing-owner``: refunds that ended unproven (``needs_owner``) or wait for float
  (``waiting_for_float``, which may never be sendable), with nonce and signed attempts.
- ``refunds mark-paid <operation id> --transaction-hash 0x...``: ``final``, after the chain shows that transaction
  moved the reserved amount to the recipient.
- ``refunds mark-unpaid <operation id> --nonce-taken-by 0x...``: ``failed``, which frees the reserved amount, once
  the chain shows that finalized operator transaction at the refund's nonce, none of its attempts and paying nothing
  to the recipient, so no attempt can ever mine. "No endpoint shows a receipt" alone is no proof: a pruned node
  forgets old transactions (2026-10-09). A ``waiting_for_float`` refund that never signed an attempt used no nonce
  and takes no flag. Still refused while the nonce is unused or any endpoint shows an attempt's receipt (PLAN.md
  section 6).
- ``recover-deposit --invoice-id inv_... --destination 0x... [--chain polygon]`` or ``recover-deposit --from-log
  FILE`` (``-`` is stdin; the ``invoice_create`` lines of ``docker logs pay-7331-api``): for a deposit Postgres no
  longer knows, derives the salt from ``PAY_INVOICE_SALT_SEED``, predicts the address through the factory, prints its
  balance in every configured asset and the ``sweepToDestination`` call that would move it (PLAN.md section 3,
  2026-10-12). Read-only and needs no database; it sends nothing. Its output holds the salt: anyone with it can sweep
  that deposit early (to its destination only), so keep it off public channels.
- ``reconcile [--chain polygon]``: read only; every check of ``ReconciliationService`` (the watcher's progress and
  heartbeat, the price feeds, stuck or failed sweeps and refunds, the operator float against refunds waiting for it,
  outcomes never applied to their invoice, stray money with no sender, long-deferred automatic refunds, Postgres's WAL
  archiving failing or stalled, money left in deposits whose payment window is over), a short table per check, exit 0
  when nothing needs the operator and 1 otherwise, so a cron can run it (2026-10-12). It prints addresses, never a key.
- ``record-operator-alert --kind backup_failed|backup_restore_drill_failed [--detail "result=exit-code ..."]``: an
  ``operator.alert`` on the operator's account from the host's backup units, through the watcher's recorder and its
  once-per-problem rule with reminders (``host_operator_alerts.py``; 2026-10-12). Needs Postgres only, so the units run
  it in the api container (``docker exec``). Exit 1 when ``PAY_OPERATOR_ACCOUNT_IDS`` is empty or its first id names no
  account: then the WARNING log line on stderr is the only trace.
- ``download-coin-logos [--chain polygon]``: writes each configured asset's logo to
  ``frontend/public/coin_logos/<symbol lowercased>.png`` from CoinGecko's token list (by token address, decimals
  checked against chains.toml); run by hand when the asset list changes and commit the files. Nothing fetches logos
  or the list at runtime.
- ``mint-passkey-enrollment-link <username> [--expires-minutes 15]``: prints a one-time link that adds a passkey to
  that account without signing in, the account recovery path (``passkey_enrollment_link_service.py``, 2026-10-15). It
  writes at once like the other commands; a new link replaces the account's unused ones. The link holds its token, so
  it goes only to the account's owner.
- ``operator list-keys|retire-key|unfreeze-key|fill-abandoned-nonces`` and ``treasury
  create-safe|setup-transactions|execute-setup|status`` (``cli_commands/operator_key_commands.py`` and
  ``treasury_commands.py`` describe each): the refund and sweeper keys and the treasury Safe that tops them up (PLAN.md
  section 5.1, 2026-10-13). ``reconcile`` prints the key report too.
"""

from datetime import timedelta
import re
from typing import Annotated

from starlette.exceptions import HTTPException
import typer
import uvloop

from app.cli_commands.coin_logo_downloader import CoinLogoDownloader
from app.cli_commands.command_argument_reader import CommandArgumentReader
from app.cli_commands.deposit_recovery_command import DepositRecoveryCommand
from app.cli_commands.host_operator_alert_command import HostOperatorAlertCommand
from app.cli_commands.operator_key_commands import OperatorKeyCommands
from app.cli_commands.passkey_enrollment_link_command import PasskeyEnrollmentLinkCommand
from app.cli_commands.reconciliation_command import ReconciliationCommand
from app.cli_commands.refund_commands import RefundCommands
from app.cli_commands.sweep_commands import SweepCommands
from app.cli_commands.treasury_commands import TreasuryCommands
from app.config import LoggingSettings
from app.payments.chain_watcher.enums import HostOperatorAlertKind
from app.payments.chain_watcher.host_operator_alerts import (
    HOST_OPERATOR_ALERT_DETAIL_MAXIMUM_LENGTH,
    HOST_OPERATOR_ALERT_DETAIL_PATTERN,
)
from app.payments.invoices.logged_invoice_creation_reader import LoggedInvoiceCreationReader
from app.payments.invoices.models import DepositRecoveryRequest
from app.shared.api_refusal_reader import ApiRefusalReader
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


@cli_application.command("download-coin-logos")
def download_coin_logos_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Write each configured asset's logo to frontend/public/coin_logos/ from CoinGecko's token list (by hand)."""
    CoinLogoDownloader().download_coin_logos(chain)


@cli_application.command("recover-deposit")
def recover_deposit_command(
    invoice_id: Annotated[str | None, typer.Option(help="inv_...", show_default=False)] = None,
    destination: Annotated[
        str | None, typer.Option(help="The invoice's destination address.", show_default=False)
    ] = None,
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
    from_log: Annotated[
        typer.FileText | None,
        typer.Option(help="The API's JSON log (docker logs pay-7331-api), - for stdin.", show_default=False),
    ] = None,
) -> None:
    """Find a deposit from its invoice id, destination and PAY_INVOICE_SALT_SEED; print its balances and the sweep
    call. Read-only, no database."""
    if from_log is not None:
        if invoice_id is not None or destination is not None:
            raise typer.BadParameter(
                "give either --from-log or --invoice-id with --destination", param_hint="--from-log"
            )
        recovery_requests = LoggedInvoiceCreationReader().read_logged_invoice_creations(from_log)
        if not recovery_requests:
            typer.echo("no invoice_create line naming a deposit address in that log", err=True)
            raise typer.Exit(1)
    elif invoice_id is not None and destination is not None:
        recovery_requests = [
            DepositRecoveryRequest(invoice_id=invoice_id, chain_key=chain, destination_address=destination)
        ]
    else:
        raise typer.BadParameter("give --invoice-id and --destination, or --from-log", param_hint="--invoice-id")
    if not uvloop.run(DepositRecoveryCommand().recover_deposits(recovery_requests)):
        raise typer.Exit(1)


@cli_application.command("sweep-invoice")
def sweep_invoice_command(
    invoice_id: Annotated[str, typer.Argument(help="inv_...")],
    skip_token: Annotated[
        list[str] | None,
        typer.Option(
            help="A configured token to leave out, e.g. a frozen USDC (repeatable); the native coin always moves."
        ),
    ] = None,
) -> None:
    """Clear ``sweep_blocked`` and record a sweep of the invoice's deposit, without the ``--skip-token`` ones."""
    uvloop.run(SweepCommands().sweep_invoice(invoice_id, skipped_asset_symbols=skip_token or []))


@cli_application.command("sweep-static-deposit-address")
def sweep_static_deposit_address_command(
    static_deposit_address_id: Annotated[str, typer.Argument(help="sda_...")],
    skip_token: Annotated[
        list[str] | None,
        typer.Option(
            help="A configured token to leave out, e.g. a frozen USDC (repeatable); kept for every later sweep of "
            "the address. The native coin always moves."
        ),
    ] = None,
    clear_skipped_tokens: Annotated[
        bool, typer.Option(help="Forget the tokens earlier --skip-token runs left out, before adding these.")
    ] = False,
) -> None:
    """Clear a static deposit address's ``sweep_blocked`` and record a sweep, without its skipped tokens."""
    uvloop.run(
        SweepCommands().sweep_static_deposit_address(
            static_deposit_address_id,
            skipped_asset_symbols=skip_token or [],
            clears_skipped_tokens=clear_skipped_tokens,
        )
    )


@cli_application.command("record-stray-payment-from-transaction")
def record_stray_payment_from_transaction_command(
    transaction_hash: Annotated[str, typer.Argument(help="A final transaction that sent another coin to a deposit.")],
    chain: Annotated[str, typer.Option(help="The chain key in chains.toml.")] = "polygon",
) -> None:
    """Record money in a coin an invoice did not ask for from its transaction, so it goes back by itself."""
    if not re.fullmatch(TRANSACTION_HASH_PATTERN, transaction_hash):
        raise typer.BadParameter("a transaction hash is 0x and 64 hex digits", param_hint="TRANSACTION_HASH")
    uvloop.run(RefundCommands().record_stray_payment_from_transaction(transaction_hash.lower(), chain_key=chain))


@refunds_application.command("list-needing-owner")
def list_refunds_needing_owner_command() -> None:
    uvloop.run(RefundCommands().list_refunds_needing_owner())


@refunds_application.command("mark-paid")
def mark_refund_paid_command(
    operation_id: Annotated[int, typer.Argument(help="The id `refunds list-needing-owner` shows.")],
    transaction_hash: Annotated[
        str, typer.Option(help="The finalized transaction that paid the recipient.", show_default=False)
    ],
) -> None:
    if not re.fullmatch(TRANSACTION_HASH_PATTERN, transaction_hash):
        raise typer.BadParameter("a transaction hash is 0x and 64 hex digits", param_hint="--transaction-hash")
    uvloop.run(
        RefundCommands().settle_refund_needing_owner(
            operation_id, paid_transaction_hash=transaction_hash.lower(), nonce_taking_transaction_hash=None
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
            show_default=False,
        ),
    ] = None,
) -> None:
    """Mark a refund failed, freeing its reserved amount, once another transaction provably took its nonce."""
    if nonce_taken_by is not None and not re.fullmatch(TRANSACTION_HASH_PATTERN, nonce_taken_by):
        raise typer.BadParameter("a transaction hash is 0x and 64 hex digits", param_hint="--nonce-taken-by")
    uvloop.run(
        RefundCommands().settle_refund_needing_owner(
            operation_id,
            paid_transaction_hash=None,
            nonce_taking_transaction_hash=nonce_taken_by.lower() if nonce_taken_by is not None else None,
        )
    )


@cli_application.command("mint-passkey-enrollment-link")
def mint_passkey_enrollment_link_command(
    username: Annotated[str, typer.Argument(help="The account's username.")],
    expires_minutes: Annotated[int, typer.Option(min=1, max=1440, help="How long the link works.")] = 15,
) -> None:
    """Print a one-time link that adds a passkey to the account without signing in (account recovery)."""
    uvloop.run(
        PasskeyEnrollmentLinkCommand().mint_passkey_enrollment_link(
            username, lifetime=timedelta(minutes=expires_minutes)
        )
    )


@cli_application.command("reconcile")
def reconcile_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Read-only check of everything that needs the operator; exit 1 when anything does."""
    CommandArgumentReader().get_enabled_chain(chain)
    if not uvloop.run(ReconciliationCommand().reconcile(chain)):
        raise typer.Exit(1)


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
    if not uvloop.run(HostOperatorAlertCommand().record_host_operator_alert(kind, detail=detail)):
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
    try:
        uvloop.run(
            OperatorKeyCommands().retire_key(
                chain, operator_address=CommandArgumentReader().read_checksum_address(address, option_name="--address")
            )
        )
    except HTTPException as error:
        typer.echo(ApiRefusalReader().read_api_refusal(error).message, err=True)
        raise typer.Exit(1) from error


@operator_keys_application.command("unfreeze-key")
def unfreeze_key_command(
    address: Annotated[str, typer.Option(help="The key's address (never its private key).")],
    reason: Annotated[str, typer.Option(help="Why the use outside pay-7331 was the owner's own; kept on the key.")],
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """Active again after a freeze, only when that use was the owner's own."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    if not reason.strip():
        raise typer.BadParameter("say why", param_hint="--reason")
    try:
        uvloop.run(
            OperatorKeyCommands().unfreeze_key(
                chain,
                operator_address=CommandArgumentReader().read_checksum_address(address, option_name="--address"),
                reason=reason,
            )
        )
    except HTTPException as error:
        typer.echo(ApiRefusalReader().read_api_refusal(error).message, err=True)
        raise typer.Exit(1) from error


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
    try:
        uvloop.run(
            TreasuryCommands().create_safe(
                chain,
                owner_address=CommandArgumentReader().read_checksum_address(
                    owner_address, option_name="--owner-address"
                ),
            )
        )
    except HTTPException as error:
        typer.echo(ApiRefusalReader().read_api_refusal(error).message, err=True)
        raise typer.Exit(1) from error


@treasury_application.command("setup-transactions")
def setup_transactions_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """The setup still missing, as a Safe Transaction Builder batch file on stdout."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    try:
        uvloop.run(TreasuryCommands().print_setup_transactions(chain))
    except HTTPException as error:
        typer.echo(ApiRefusalReader().read_api_refusal(error).message, err=True)
        raise typer.Exit(1) from error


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
    try:
        succeeded = uvloop.run(TreasuryCommands().execute_setup(chain, owner_private_key=owner_private_key))
    except HTTPException as error:
        typer.echo(ApiRefusalReader().read_api_refusal(error).message, err=True)
        raise typer.Exit(1) from error
    if not succeeded:
        raise typer.Exit(1)


@treasury_application.command("status")
def status_command(
    chain: Annotated[str, typer.Option(help="A chains.toml key among PAY_ENABLED_CHAINS.")] = "polygon",
) -> None:
    """The Safe's owners, module, delegates and balances and each key's allowance; exit 1 when something is missing."""
    CommandArgumentReader().require_chain_with_operator_keys(chain)
    try:
        healthy = uvloop.run(TreasuryCommands().print_status(chain))
    except HTTPException as error:
        typer.echo(ApiRefusalReader().read_api_refusal(error).message, err=True)
        raise typer.Exit(1) from error
    if not healthy:
        raise typer.Exit(1)


if __name__ == "__main__":
    LoggingConfigurator().configure_logging(LoggingSettings().log_level)
    cli_application()
