"""``python -m app.cli treasury ...``: the treasury Safe the operator keys are topped up from (2026-10-13; PLAN.md
section 5, "Treasury"; ``settlements/treasury_service.py``).

- ``create-safe --chain polygon --owner-address 0x...``: a SafeL2 proxy with that one owner and threshold 1, sent by
  the watcher from the refund key (it needs a little gas). An operator key's address is refused as the owner.
  Prints the Safe's address, the same on every run for the same owner. Set ``PAY_TREASURY_SAFE_ADDRESS_<CHAIN>`` to it and restart the watcher.
- ``setup-transactions --chain polygon``: a Safe Transaction Builder batch file on stdout (what each call does on
  stderr) that enables the Allowance Module, adds every active key as a delegate with its daily allowances, and
  removes frozen, retired and no longer configured keys. Load it in the Safe app, check it and sign it there.
- ``execute-setup --chain polygon --owner-key-environment-variable NAME``: the same batch sent at once by the owner's
  key, read from the named environment variable (never an operator key's). For fork e2e and test Safes only.
- ``status --chain polygon``: the Safe's owners, threshold, module, delegates, the setup still missing, balances and
  each key's allowance.
"""

from pydantic import SecretStr
from pydantic_core import to_json
from pydantic_settings import BaseSettings, EnvSettingsSource
import typer

from app.cli_commands.operator_key_report_formatter import OperatorKeyReportFormatter
from app.lifespan.cli_resources_opener import CliResourcesOpener
from app.lifespan.resources import CliInvoiceResources
from app.payments.settlements.configuration import OPERATOR_KEY_VARIABLE_PREFIXES
from app.payments.settlements.safe_batch_file_builder import SafeBatchFileBuilder
from app.payments.settlements.treasury_service import TreasuryService


class TreasuryCommands:
    """Runs the ``treasury`` commands on one chain's treasury Safe."""

    async def create_safe(self, chain_key: str, *, owner_address: str) -> None:
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            creation = await self.build_treasury_service(resources, chain_key=chain_key).create_safe(
                owner_address=owner_address
            )
        explanation = {
            "deployed": "already deployed",
            "recorded": f"recorded as operation {creation.operation_id}; the watcher sends it from the refund key",
            "under_way": f"operation {creation.operation_id} is already sending it",
        }[creation.state]
        typer.echo(f"treasury Safe {creation.safe_address}: {explanation}")
        typer.echo(f"then set PAY_TREASURY_SAFE_ADDRESS_{chain_key.upper()}={creation.safe_address} and restart")

    async def print_setup_transactions(self, chain_key: str) -> None:
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            treasury_service = self.build_treasury_service(resources, chain_key=chain_key)
            calls = await treasury_service.build_setup_calls()
            safe_address, _ = treasury_service.configured_safe_and_module()
            chain = treasury_service.chain
        if not calls:
            typer.echo("nothing to set up: the Safe already matches the keys and their allowances", err=True)
            return
        for call in calls:
            typer.echo(f"- {call.description}", err=True)
        batch = SafeBatchFileBuilder().build_batch(calls, chain=chain, safe_address=safe_address)
        typer.echo(to_json(batch, indent=2, ensure_ascii=True).decode())

    def read_owner_private_key(self, variable_name: str) -> SecretStr:
        """The Safe owner's key from the environment variable the operator named, matched exactly; an operator key's
        variable is refused before it is read."""
        if variable_name.startswith(OPERATOR_KEY_VARIABLE_PREFIXES):
            raise typer.BadParameter(
                "that is an operator key's variable: the Safe's owner is never an operator key",
                param_hint="--owner-key-environment-variable",
            )
        owner_private_key = EnvSettingsSource(BaseSettings, case_sensitive=True).env_vars.get(variable_name)
        if not owner_private_key:
            raise typer.BadParameter(
                "that environment variable is empty", param_hint="--owner-key-environment-variable"
            )
        return SecretStr(owner_private_key)

    async def execute_setup(self, chain_key: str, *, owner_private_key: SecretStr) -> bool:
        """False when the setup transaction reverted or had no receipt in time."""
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            execution = await self.build_treasury_service(resources, chain_key=chain_key).execute_setup(
                owner_private_key=owner_private_key
            )
        if execution.transaction_hash is None:
            typer.echo("nothing to set up: the Safe already matches the keys and their allowances")
            return True
        verdict = "done" if execution.succeeded else "FAILED (reverted or no receipt in time)"
        typer.echo(f"setup of {execution.call_count} calls {verdict}: {execution.transaction_hash}")
        return execution.succeeded

    async def print_status(self, chain_key: str) -> bool:
        """False when a setup call is missing or a key needs the operator."""
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            status = await self.build_treasury_service(resources, chain_key=chain_key).read_status()
        owners_text = "unreadable" if status.owners is None else ", ".join(status.owners) or "none (no Safe there)"
        typer.echo(f"treasury Safe {status.safe_address}: owners {owners_text}, threshold {status.threshold}")
        typer.echo(f"Allowance Module enabled: {status.module_enabled}")
        for address, is_delegate in status.delegates.items():
            typer.echo(f"  delegate {address}: {'unreadable' if is_delegate is None else is_delegate}")
        for description in status.pending_setup_calls:
            typer.echo(f"  setup missing: {description}")
        for line in OperatorKeyReportFormatter().format_lines(status.key_report):
            typer.echo(line)
        return not status.pending_setup_calls and not status.key_report.findings

    def build_treasury_service(self, resources: CliInvoiceResources, *, chain_key: str) -> TreasuryService:
        wiring = resources.invoice_wiring
        key_addresses = wiring.operator_key_addresses.get(chain_key)
        if key_addresses is None:
            raise typer.BadParameter(
                f"PAY_OPERATOR_PRIVATE_KEY_{chain_key.upper()} is not set here: run the CLI in the watcher container",
                param_hint="--chain",
            )
        return TreasuryService(
            chain=wiring.chains_service.get_evm_chain(chain_key),
            key_addresses=key_addresses,
            rpc_client=wiring.rpc_clients[chain_key],
            session_factory=resources.database.session_factory,
        )
