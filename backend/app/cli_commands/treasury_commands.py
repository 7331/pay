"""The ``treasury`` commands: the Safe that tops up the operator keys. An operator key can never
be its owner, and ``execute-setup`` is for fork and test Safes only."""

from datetime import UTC, datetime

from eth_utils import keccak
from pydantic import JsonValue, SecretStr
from pydantic_core import to_json
from pydantic_settings import BaseSettings, EnvSettingsSource
import typer

from app.cli_commands.operator_key_report import format_operator_key_report, get_key_addresses
from app.infrastructure.safe_api.models import SafeCall
from app.lifespan.cli_resources_opener import open_cli_invoice_resources
from app.lifespan.models import CLIInvoiceResources
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.configuration import OPERATOR_KEY_VARIABLE_PREFIXES
from app.payments.settlements.treasury_service import TreasuryService


async def create_treasury_safe(chain_key: str, *, owner_address: str) -> None:
    async with open_cli_invoice_resources() as resources:
        creation = await build_treasury_service(resources, chain_key=chain_key).create_safe(owner_address=owner_address)
    explanation = {
        "deployed": "already deployed",
        "recorded": f"recorded as operation {creation.operation_id}; the watcher sends it from the refund key",
        "under_way": f"operation {creation.operation_id} is already sending it",
    }[creation.state]
    typer.echo(f"treasury Safe {creation.safe_address}: {explanation}")
    typer.echo(f"then set PAY_TREASURY_SAFE_ADDRESS_{chain_key.upper()}={creation.safe_address} and restart")


async def print_treasury_setup_transactions(chain_key: str) -> None:
    async with open_cli_invoice_resources() as resources:
        treasury_service = build_treasury_service(resources, chain_key=chain_key)
        calls = await treasury_service.build_setup_calls()
        safe_address, _ = treasury_service.configured_safe_and_module()
        chain = treasury_service.chain
    if not calls:
        typer.echo("nothing to set up: the Safe already matches the keys and their allowances", err=True)
        return
    for call in calls:
        typer.echo(f"- {call.description}", err=True)
    batch = build_transaction_builder_batch(calls, chain=chain, safe_address=safe_address)
    typer.echo(to_json(batch, indent=2, ensure_ascii=True).decode())


def read_owner_private_key(variable_name: str) -> SecretStr:
    """The Safe owner's key from the environment variable the operator named, matched exactly; an operator key's
    variable is never read."""
    if variable_name.startswith(OPERATOR_KEY_VARIABLE_PREFIXES):
        raise typer.BadParameter(
            "that is an operator key's variable: the Safe's owner is never an operator key",
            param_hint="--owner-key-environment-variable",
        )
    environment_variables = EnvSettingsSource(BaseSettings, case_sensitive=True).env_vars
    if not (owner_private_key := environment_variables.get(variable_name)):
        raise typer.BadParameter("that environment variable is empty", param_hint="--owner-key-environment-variable")
    return SecretStr(owner_private_key)


async def execute_treasury_setup(chain_key: str, *, owner_private_key: SecretStr) -> bool:
    """False when the setup transaction reverted or had no receipt in time."""
    async with open_cli_invoice_resources() as resources:
        execution = await build_treasury_service(resources, chain_key=chain_key).execute_setup(
            owner_private_key=owner_private_key
        )
    if execution.transaction_hash is None:
        typer.echo("nothing to set up: the Safe already matches the keys and their allowances")
        return True
    verdict = "done" if execution.succeeded else "FAILED (reverted or no receipt in time)"
    typer.echo(f"setup of {execution.call_count} calls {verdict}: {execution.transaction_hash}")
    return execution.succeeded


async def print_treasury_status(chain_key: str) -> bool:
    """False when a setup call is missing or a key needs the operator."""
    async with open_cli_invoice_resources() as resources:
        status = await build_treasury_service(resources, chain_key=chain_key).read_status()
    owners_text = "unreadable" if status.owners is None else ", ".join(status.owners) or "none (no Safe there)"
    typer.echo(f"treasury Safe {status.safe_address}: owners {owners_text}, threshold {status.threshold}")
    typer.echo(f"Allowance Module enabled: {status.module_enabled}")
    for address, is_delegate in status.delegates.items():
        typer.echo(f"  delegate {address}: {'unreadable' if is_delegate is None else is_delegate}")
    for description in status.pending_setup_calls:
        typer.echo(f"  setup missing: {description}")
    for line in format_operator_key_report(status.key_report):
        typer.echo(line)
    return not status.pending_setup_calls and not status.key_report.findings


def build_treasury_service(resources: CLIInvoiceResources, *, chain_key: str) -> TreasuryService:
    wiring = resources.invoice_wiring
    return TreasuryService(
        chain=wiring.chains_service.get_evm_chain(chain_key),
        key_addresses=get_key_addresses(wiring, chain_key=chain_key),
        rpc_client=wiring.rpc_clients[chain_key],
        session_factory=resources.database.session_factory,
    )


def build_transaction_builder_batch(
    calls: list[SafeCall], *, chain: EVMChainConfiguration, safe_address: str
) -> dict[str, JsonValue]:
    """The batch file the Safe app's Transaction Builder loads. Its ``meta.checksum`` is ``calculateChecksum``'s: the
    keccak of the batch serialized with ``meta.name`` null."""
    # Format and checksum checked 2026-10-13: ``src/lib/checksum.ts`` and ``src/typings/models.ts`` in
    # https://github.com/safe-global/safe-react-apps/tree/development/apps/tx-builder.
    meta: dict[str, JsonValue] = {
        "name": f"pay-7331 treasury setup ({chain.name})",
        "description": "; ".join(call.description for call in calls),
        "txBuilderVersion": "1.18.0",
        "createdFromSafeAddress": safe_address,
        "createdFromOwnerAddress": "",
    }
    batch: dict[str, JsonValue] = {
        "version": "1.0",
        "chainId": str(chain.chain_id),
        "createdAt": int(datetime.now(UTC).timestamp() * 1000),
        "meta": meta,
        "transactions": [{"to": call.to, "value": "0", "data": "0x" + call.data.hex()} for call in calls],
    }
    checksum = "0x" + keccak(text=serialize_for_checksum({**batch, "meta": {**meta, "name": None}})).hex()
    return {**batch, "meta": {**meta, "checksum": checksum}}


def serialize_for_checksum(value: JsonValue) -> str:
    """The Transaction Builder's ``serializeJSONObject``: an object as its sorted key list then each value followed
    by a comma, an array element by element, anything else as ``JSON.stringify``."""
    match value:
        case list():
            return "[" + ",".join(serialize_for_checksum(element) for element in value) + "]"
        case dict():
            keys = sorted(value)
            return (
                "{" + to_json(keys).decode() + "".join(serialize_for_checksum(value[key]) + "," for key in keys) + "}"
            )
        case _:
            return to_json(value).decode()
