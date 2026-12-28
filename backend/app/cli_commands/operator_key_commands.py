"""``python -m app.cli operator ...``: the operator keys of a chain (2026-10-13; PLAN.md section 5, "Operator keys").

- ``list-keys --chain polygon``: every key the chain knows (configured or only in ``operator_key_states``), its role,
  status and why, its nonce at ``latest`` against the allocator's next, its active operations, balances and Allowance
  Module allowances, the treasury Safe's balances, and what needs the operator. Read-only.
- ``retire-key --chain polygon --address 0x...``: no new work for the key. The watcher returns what it holds to the
  configured treasury Safe once its last operation ends (tokens first, then its native coin once); without a treasury
  its funds are moved by hand.
- ``unfreeze-key --chain polygon --address 0x... --reason "..."``: only when the use that froze it was the owner's
  own. The allocator moves up to the key's pending nonce count, so the nonces used elsewhere are skipped.
- ``fill-abandoned-nonces --chain polygon --address 0x...``: a 0-value transfer of the frozen key to itself at each
  nonce it was handed but never used (``abandoned_nonce_service.py``); ``unfreeze-key`` and ``retire-key`` refuse a
  frozen key until none is left.

It prints addresses, never a key.
"""

import asyncio
import time

import typer

from app.cli_commands.operator_key_report_formatter import OperatorKeyReportFormatter
from app.cli_commands.operator_key_report_reader import OperatorKeyReportReader
from app.infrastructure.evm_rpc_api.endpoint import EvmRpcEndpoint
from app.lifespan.cli_resources_opener import CliResourcesOpener
from app.lifespan.resources import CliInvoiceResources
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EvmChainConfiguration
from app.payments.settlements.abandoned_nonce_service import AbandonedNonceService
from app.payments.settlements.configuration import SettlementConfigurationReader
from app.payments.settlements.enums import OperatorKeyStatus
from app.payments.settlements.operator_key_service import OperatorKeyService

# How long ``fill-abandoned-nonces`` waits for its transfers to mine: a few Polygon blocks with room for a slow pool.
ABANDONED_NONCE_FILL_WAIT_SECONDS = 180


class OperatorKeyCommands:
    """Runs the ``operator`` commands on one chain's refund key and sweeper pool."""

    async def list_keys(self, chain_key: str) -> bool:
        """False when a key needs the operator."""
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            report = await OperatorKeyReportReader().read_report(resources, chain=chain)
        for line in OperatorKeyReportFormatter().format_lines(report):
            typer.echo(line)
        return not report.findings

    async def retire_key(self, chain_key: str, *, operator_address: str) -> None:
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            await self.refuse_frozen_key_with_abandoned_nonces(
                resources, chain=chain, operator_address=operator_address
            )
            async with resources.database.session_factory() as session, session.begin():
                key_state = await OperatorKeyService(session).retire_key(chain_key, operator_address=operator_address)
        returns = (
            "the watcher returns what it holds to the treasury Safe once its operations end"
            if ChainFactsService().has_enabled_treasury(chain)
            else "no treasury Safe is configured: move what it holds by hand"
        )
        typer.echo(f"operator key {key_state.key_id} ({key_state.role.value}) retired; {returns}")

    async def unfreeze_key(self, chain_key: str, *, operator_address: str, reason: str) -> None:
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            await self.refuse_frozen_key_with_abandoned_nonces(
                resources, chain=chain, operator_address=operator_address
            )

            async def read_pending_count(endpoint: EvmRpcEndpoint) -> int:
                return await endpoint.read_transaction_count(operator_address, block_tag="pending")

            pending_transaction_count = await resources.invoice_wiring.rpc_clients[chain_key].call_with_failover(
                read_pending_count
            )
            async with resources.database.session_factory() as session, session.begin():
                key_state = await OperatorKeyService(session).unfreeze_key(
                    chain_key,
                    operator_address=operator_address,
                    reason=reason,
                    pending_transaction_count=pending_transaction_count,
                )
        typer.echo(
            f"operator key {key_state.key_id} ({key_state.role.value}) active again; "
            f"its next nonce is at least {pending_transaction_count}"
        )

    async def fill_abandoned_nonces(self, chain_key: str, *, operator_address: str) -> bool:
        """True once every abandoned nonce is used (the key's ``latest`` count passed the last one)."""
        key_ring = SettlementConfigurationReader().read_operator_key_ring(chain_key)
        account = key_ring.find_account(operator_address) if key_ring is not None else None
        if account is None:
            raise typer.BadParameter(
                "not a key configured here: run the CLI in the watcher container, or send the key's 0-value transfers "
                "to itself by hand",
                param_hint="--address",
            )
        async with CliResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            abandoned_nonce_service = self.build_abandoned_nonce_service(resources, chain=chain)
            fills = await abandoned_nonce_service.fill_abandoned_nonces(account)
            if not fills:
                typer.echo(f"{operator_address} has no abandoned nonce")
                return True
            for fill in fills:
                typer.echo(
                    f"nonce {fill.nonce}: {fill.transaction_hash} sent, {fill.accepting_endpoints} endpoints accepted it"
                )
            last_filled_nonce = max(fill.nonce for fill in fills)
            deadline = time.monotonic() + ABANDONED_NONCE_FILL_WAIT_SECONDS
            while time.monotonic() < deadline:
                if await abandoned_nonce_service.read_latest_transaction_count(operator_address) > last_filled_nonce:
                    typer.echo("every abandoned nonce is used; `unfreeze-key` or `retire-key` may run now")
                    return True
                await asyncio.sleep(5)
        typer.echo(
            f"not all mined in {ABANDONED_NONCE_FILL_WAIT_SECONDS} s (fees at the cap, or an old attempt still "
            "pending): run this again later",
            err=True,
        )
        return False

    async def refuse_frozen_key_with_abandoned_nonces(
        self, resources: CliInvoiceResources, *, chain: EvmChainConfiguration, operator_address: str
    ) -> None:
        """A frozen key signs again (unfrozen, or retired for its returns) only with no nonce gap before its next
        one."""
        async with resources.database.session_factory() as session:
            key_states = await OperatorKeyService(session).list_key_states(chain.key)
        if any(
            key_state.operator_address == operator_address and key_state.status == OperatorKeyStatus.FROZEN
            for key_state in key_states
        ):
            await self.build_abandoned_nonce_service(resources, chain=chain).refuse_when_abandoned_nonces(
                operator_address
            )

    def build_abandoned_nonce_service(
        self, resources: CliInvoiceResources, *, chain: EvmChainConfiguration
    ) -> AbandonedNonceService:
        return AbandonedNonceService(
            chain=chain,
            session_factory=resources.database.session_factory,
            rpc_client=resources.invoice_wiring.rpc_clients[chain.key],
        )
