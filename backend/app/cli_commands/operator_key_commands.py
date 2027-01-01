"""The ``operator`` commands: a chain's refund and sweeper keys. They print addresses, never a
key."""

import asyncio
import time

import typer

from app.cli_commands.operator_key_report import format_operator_key_report, read_operator_key_report
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.lifespan.cli_resources_opener import open_cli_invoice_resources
from app.lifespan.models import CLIInvoiceResources
from app.payments.chains.chain_facts_service import get_native_asset, has_enabled_treasury
from app.payments.chains.enums import OperatorKeyRole
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.abandoned_nonce_service import AbandonedNonceService
from app.payments.settlements.configuration import read_operator_key_ring
from app.payments.settlements.operator_key_service import OperatorKeyService


async def list_operator_keys(chain_key: str) -> bool:
    """False when a key needs the operator."""
    async with open_cli_invoice_resources() as resources:
        chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
        report = await read_operator_key_report(resources, chain=chain)
    for line in format_operator_key_report(report):
        typer.echo(line)
    return not report.findings


async def retire_operator_key(chain_key: str, *, operator_address: str) -> None:
    async with open_cli_invoice_resources() as resources:
        chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
        latest_transaction_count = await build_abandoned_nonce_service(
            resources, chain=chain
        ).read_latest_transaction_count(operator_address)
        async with resources.database.session_factory() as session, session.begin():
            key_state = await OperatorKeyService(session).retire_key(
                chain_key, operator_address=operator_address, latest_transaction_count=latest_transaction_count
            )
    returns = (
        "the watcher returns what it holds to the treasury Safe once its sent transactions are final, so keep it "
        "configured until then"
        if has_enabled_treasury(chain)
        else "no treasury Safe is configured: move what it holds by hand"
    )
    typer.echo(f"operator key {key_state.id} ({key_state.role.value}) retired; {returns}")
    if key_state.role == OperatorKeyRole.REFUND:
        typer.echo(
            f"no refund on {chain.name} is paid until PAY_OPERATOR_PRIVATE_KEY_{chain_key.upper()} is a new key: "
            "refunds wait and then go out by themselves. If you set it before this key is empty, list this key in "
            f"PAY_SWEEPER_PRIVATE_KEYS_{chain_key.upper()} so it can still return its money"
        )


async def unfreeze_operator_key(chain_key: str, *, operator_address: str, reason: str) -> None:
    async with open_cli_invoice_resources() as resources:
        chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
        latest_transaction_count = await build_abandoned_nonce_service(
            resources, chain=chain
        ).read_latest_transaction_count(operator_address)

        async def read_pending_count(endpoint: EVMRPCEndpoint) -> int:
            return await endpoint.read_transaction_count(operator_address, block_tag="pending")

        pending_transaction_count = await resources.invoice_wiring.rpc_clients[chain_key].call_with_failover(
            read_pending_count
        )
        async with resources.database.session_factory() as session, session.begin():
            key_state = await OperatorKeyService(session).unfreeze_key(
                chain_key,
                operator_address=operator_address,
                reason=reason,
                latest_transaction_count=latest_transaction_count,
                pending_transaction_count=pending_transaction_count,
            )
    typer.echo(
        f"operator key {key_state.id} ({key_state.role.value}) active again; "
        f"its next nonce is at least {pending_transaction_count}"
    )


async def fill_abandoned_nonces(
    chain_key: str,
    *,
    operator_address: str,
    # How long ``fill-abandoned-nonces`` waits for its transfers to mine: a few Polygon blocks with room for a slow pool.
    abandoned_nonce_fill_wait_seconds: int = 180,
) -> bool:
    """True once every abandoned nonce is used (the key's ``latest`` count passed the last one)."""
    key_ring = read_operator_key_ring(chain_key)
    if key_ring is None or (account := key_ring.accounts_by_address.get(operator_address)) is None:
        raise typer.BadParameter(
            "not a key configured here: run the CLI in the watcher container, or send the key's 0-value transfers "
            "to itself by hand",
            param_hint="--address",
        )
    async with open_cli_invoice_resources() as resources:
        chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
        abandoned_nonce_service = build_abandoned_nonce_service(resources, chain=chain)
        if not (fills := await abandoned_nonce_service.fill_abandoned_nonces(account)):
            typer.echo(f"{operator_address} has no abandoned nonce")
            return True
        for fill in fills:
            typer.echo(f"nonce {fill.nonce}: {fill.transaction_hash}, {fill.accepting_endpoints} nodes took it")
        if any(fill.accepting_endpoints == 0 for fill in fills):
            typer.echo(
                f"no node took the transfer at nonce "
                f"{', '.join(str(fill.nonce) for fill in fills if fill.accepting_endpoints == 0)}, so that gap is "
                f"still there. Either the key cannot pay the gas (send {operator_address} some "
                f"{get_native_asset(chain).symbol}), or an older transaction at that nonce is "
                "still pending (wait for it), or no node answered. Then run this again",
                err=True,
            )
            return False
        last_filled_nonce = max(fill.nonce for fill in fills)
        deadline = time.monotonic() + abandoned_nonce_fill_wait_seconds
        while time.monotonic() < deadline:
            if await abandoned_nonce_service.read_latest_transaction_count(operator_address) > last_filled_nonce:
                typer.echo("every abandoned nonce is used; `unfreeze-key` or `retire-key` may run now")
                return True
            await asyncio.sleep(5)
    typer.echo(
        f"not all mined in {abandoned_nonce_fill_wait_seconds} s (fees at the cap, or an old attempt still "
        "pending): run this again later",
        err=True,
    )
    return False


def build_abandoned_nonce_service(
    resources: CLIInvoiceResources, *, chain: EVMChainConfiguration
) -> AbandonedNonceService:
    return AbandonedNonceService(
        chain=chain,
        session_factory=resources.database.session_factory,
        rpc_client=resources.invoice_wiring.rpc_clients[chain.key],
    )
