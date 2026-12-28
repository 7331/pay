"""The ``operator`` commands: a chain's refund and sweeper keys (PLAN.md section 5.1). They print addresses, never a
key."""

import asyncio
import time

import typer

from app.cli_commands.operator_key_report_formatter import OperatorKeyReportFormatter
from app.cli_commands.operator_key_report_reader import OperatorKeyReportReader
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.lifespan.cli_resources_opener import CLIResourcesOpener
from app.lifespan.resources import CLIInvoiceResources
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.settlements.abandoned_nonce_service import AbandonedNonceService
from app.payments.settlements.configuration import SettlementConfigurationReader
from app.payments.settlements.enums import OperatorKeyRole
from app.payments.settlements.operator_key_service import OperatorKeyService

# How long ``fill-abandoned-nonces`` waits for its transfers to mine: a few Polygon blocks with room for a slow pool.
ABANDONED_NONCE_FILL_WAIT_SECONDS = 180


class OperatorKeyCommands:
    """Runs the ``operator`` commands on one chain's refund key and sweeper pool."""

    async def list_keys(self, chain_key: str) -> bool:
        """False when a key needs the operator."""
        async with CLIResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            report = await OperatorKeyReportReader().read_report(resources, chain=chain)
        for line in OperatorKeyReportFormatter().format_lines(report):
            typer.echo(line)
        return not report.findings

    async def retire_key(self, chain_key: str, *, operator_address: str) -> None:
        async with CLIResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            latest_transaction_count = await self.build_abandoned_nonce_service(
                resources, chain=chain
            ).read_latest_transaction_count(operator_address)
            async with resources.database.session_factory() as session, session.begin():
                key_state = await OperatorKeyService(session).retire_key(
                    chain_key, operator_address=operator_address, latest_transaction_count=latest_transaction_count
                )
        returns = (
            "the watcher returns what it holds to the treasury Safe once its sent transactions are final, so keep it "
            "configured until then"
            if ChainFactsService().has_enabled_treasury(chain)
            else "no treasury Safe is configured: move what it holds by hand"
        )
        typer.echo(f"operator key {key_state.key_id} ({key_state.role.value}) retired; {returns}")
        if key_state.role == OperatorKeyRole.REFUND:
            typer.echo(
                f"no refund on {chain.name} is paid until PAY_OPERATOR_PRIVATE_KEY_{chain_key.upper()} is a new key: "
                "refunds wait and then go out by themselves. If you set it before this key is empty, list this key in "
                f"PAY_SWEEPER_PRIVATE_KEYS_{chain_key.upper()} so it can still return its money"
            )

    async def unfreeze_key(self, chain_key: str, *, operator_address: str, reason: str) -> None:
        async with CLIResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            latest_transaction_count = await self.build_abandoned_nonce_service(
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
        async with CLIResourcesOpener().open_cli_invoice_resources() as resources:
            chain = resources.invoice_wiring.chains_service.get_evm_chain(chain_key)
            abandoned_nonce_service = self.build_abandoned_nonce_service(resources, chain=chain)
            fills = await abandoned_nonce_service.fill_abandoned_nonces(account)
            if not fills:
                typer.echo(f"{operator_address} has no abandoned nonce")
                return True
            for fill in fills:
                typer.echo(f"nonce {fill.nonce}: {fill.transaction_hash}, {fill.accepting_endpoints} nodes took it")
            if any(fill.accepting_endpoints == 0 for fill in fills):
                typer.echo(
                    f"no node took the transfer at nonce "
                    f"{', '.join(str(fill.nonce) for fill in fills if fill.accepting_endpoints == 0)}, so that gap is "
                    f"still there. Either the key cannot pay the gas (send {operator_address} some "
                    f"{ChainFactsService().get_native_asset(chain).symbol}), or an older transaction at that nonce is "
                    "still pending (wait for it), or no node answered. Then run this again",
                    err=True,
                )
                return False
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

    def build_abandoned_nonce_service(
        self, resources: CLIInvoiceResources, *, chain: EVMChainConfiguration
    ) -> AbandonedNonceService:
        return AbandonedNonceService(
            chain=chain,
            session_factory=resources.database.session_factory,
            rpc_client=resources.invoice_wiring.rpc_clients[chain.key],
        )
