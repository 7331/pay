"""What ``reconcile`` finds left behind: every invoice deposit and static deposit address that holds at least a minimum
sweep at the finalized block with no sweep under way. The watcher never runs it, since reading every balance is too much
for it."""

from collections.abc import Sequence

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHeads
from app.payments.chain_watcher.holder_balance_reader import HolderBalanceReader
from app.payments.chain_watcher.models import ReconciliationCheckResult, ReconciliationFinding
from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.reconciliation_service import InvoiceReconciliationService
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.service import SettlementService
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

# Deposits per page of the database read.
DEPOSITS_PER_PAGE = 1_000


class DepositBalanceReconciliationService:
    def __init__(self, session: AsyncSession, *, redis: Redis, wiring: InvoiceWiring) -> None:
        self.wiring = wiring
        self.invoice_reconciliation_service = InvoiceReconciliationService(session)
        self.settlement_service = SettlementService(session, operator_key_addresses=wiring.operator_key_addresses)
        self.static_deposit_readings_service = StaticDepositReadingsService(session, redis=redis, wiring=wiring)
        self.holder_balance_reader = HolderBalanceReader()

    async def read_finalized_balances(
        self, chain: EVMChainConfiguration, *, holder_addresses: Sequence[str]
    ) -> tuple[int, list[dict[str, int | None]]]:
        """The finalized block's number and each address's balances there."""

        async def read_on(endpoint: EVMRPCEndpoint) -> tuple[BlockHeads, list[dict[str, int | None]]]:
            # Heads and balances from one endpoint: another may not know the pinned block hash.
            block_heads = await endpoint.read_block_heads()
            return block_heads, await self.holder_balance_reader.read_holder_balances(
                endpoint,
                holder_addresses=holder_addresses,
                assets=chain.assets,
                block_hash=block_heads.finalized.hash,
            )

        block_heads, balances = await self.wiring.rpc_clients[chain.key].call_with_failover(read_on)
        return block_heads.finalized.number, balances

    def select_sweepable_balances(
        self, chain: EVMChainConfiguration, *, balances_by_symbol: dict[str, int | None]
    ) -> dict[str, int]:
        return {
            asset.symbol: balance
            for asset in chain.assets
            if (balance := balances_by_symbol[asset.symbol]) is not None
            and balance > 0
            and balance >= AssetFactsService().get_minimum_sweep_base_units(asset)
        }

    def describe_holdings(self, chain: EVMChainConfiguration, *, held_by_symbol: dict[str, int]) -> str:
        """Coin by coin in the chain's order ("1.5 USDC, 2 POL")."""
        return ", ".join(
            f"{DecimalAmountFormatter().format_base_units(held_by_symbol[asset.symbol], decimals=asset.decimals)} "
            f"{asset.symbol}"
            for asset in chain.assets
            if asset.symbol in held_by_symbol
        )

    async def check_deposit_balances(
        self, chain: EVMChainConfiguration, *, chain_unreadable_finding: ReconciliationFinding
    ) -> ReconciliationCheckResult:
        deposits = []
        after_invoice_id: str | None = None
        while True:
            page = await self.invoice_reconciliation_service.list_deposits_after(
                chain.key, after_invoice_id=after_invoice_id, limit=DEPOSITS_PER_PAGE
            )
            deposits.extend(page)
            if len(page) < DEPOSITS_PER_PAGE:
                break
            after_invoice_id = page[-1].invoice_id
        try:
            finalized_block_number, balances_per_deposit = await self.read_finalized_balances(
                chain, holder_addresses=[deposit.deposit_address for deposit in deposits]
            )
        except httpx.HTTPError:
            return ReconciliationCheckResult(
                check_name="deposit_balances",
                summary=f"{len(deposits)} deposits, balances not readable",
                findings=[chain_unreadable_finding],
            )
        balances_by_invoice = {
            deposit.invoice_id: balances for deposit, balances in zip(deposits, balances_per_deposit, strict=True)
        }
        held_by_invoice = {
            invoice_id: held
            for invoice_id, balances in sorted(balances_by_invoice.items())
            if (held := self.select_sweepable_balances(chain, balances_by_symbol=balances))
        }
        states = await self.invoice_reconciliation_service.list_settlement_states(list(held_by_invoice))
        swept_invoice_ids = await self.settlement_service.list_invoice_ids_with_active_sweep(list(held_by_invoice))
        findings: list[ReconciliationFinding] = []
        for state in states:
            if not state.payment_window_over or state.invoice_id in swept_invoice_ids:
                continue
            held_text = self.describe_holdings(chain, held_by_symbol=held_by_invoice[state.invoice_id])
            findings.append(
                ReconciliationFinding(
                    problem_key=f"deposit_unswept:{state.invoice_id}",
                    invoice_id=state.invoice_id,
                    message=f"{state.invoice_id} ({state.status}) holds {held_text} at the finalized block and no "
                    f"sweep is under way: `sweep-invoice {state.invoice_id}`.",
                    columns={
                        "invoice": state.invoice_id,
                        "status": state.status,
                        "holds": held_text,
                        "sweep blocked": "yes" if state.sweep_blocked else "no",
                    },
                )
            )
        findings.extend(
            ReconciliationFinding(
                problem_key=f"deposit_unreadable:{invoice_id}",
                invoice_id=invoice_id,
                message=f"A balance of {invoice_id}'s deposit could not be read.",
                columns={"invoice": invoice_id, "status": "", "holds": "unreadable", "sweep blocked": ""},
            )
            for invoice_id, balances in sorted(balances_by_invoice.items())
            if None in balances.values()
        )
        return ReconciliationCheckResult(
            check_name="deposit_balances",
            summary=f"{len(deposits)} deposits in {len(chain.assets)} assets at finalized block "
            f"{finalized_block_number}; {len(held_by_invoice)} hold at least a minimum sweep",
            findings=findings,
        )

    async def check_static_deposit_balances(
        self, chain: EVMChainConfiguration, *, chain_unreadable_finding: ReconciliationFinding
    ) -> ReconciliationCheckResult:
        """The scan asks for a sweep whenever it reads such money, so this is one that never got asked."""
        static_deposits = []
        after_static_deposit_address_id: str | None = None
        while True:
            page = await self.static_deposit_readings_service.list_chain_static_deposits_after(
                chain.key, after_static_deposit_address_id=after_static_deposit_address_id, limit=DEPOSITS_PER_PAGE
            )
            static_deposits.extend(page)
            if len(page) < DEPOSITS_PER_PAGE:
                break
            after_static_deposit_address_id = page[-1].static_deposit_address_id
        try:
            finalized_block_number, balances_per_address = await self.read_finalized_balances(
                chain, holder_addresses=[static_deposit.deposit_address for static_deposit in static_deposits]
            )
        except httpx.HTTPError:
            return ReconciliationCheckResult(
                check_name="static_deposit_balances",
                summary=f"{len(static_deposits)} static deposit addresses, balances not readable",
                findings=[chain_unreadable_finding],
            )
        held_by_address_id: dict[str, dict[str, int]] = {}
        unreadable_address_ids: list[str] = []
        for static_deposit, balances in zip(static_deposits, balances_per_address, strict=True):
            if None in balances.values():
                unreadable_address_ids.append(static_deposit.static_deposit_address_id)
            if held := {
                symbol: balance
                for symbol, balance in self.select_sweepable_balances(chain, balances_by_symbol=balances).items()
                if symbol not in static_deposit.skipped_sweep_token_symbols
            }:
                held_by_address_id[static_deposit.static_deposit_address_id] = held
        swept_address_ids = (
            await self.static_deposit_readings_service.list_static_deposit_address_ids_with_active_sweep(
                sorted(held_by_address_id)
            )
        )
        findings: list[ReconciliationFinding] = []
        for static_deposit_address_id, held_by_symbol in sorted(held_by_address_id.items()):
            if static_deposit_address_id in swept_address_ids:
                continue
            held_text = self.describe_holdings(chain, held_by_symbol=held_by_symbol)
            findings.append(
                ReconciliationFinding(
                    problem_key=f"static_deposit_unswept:{static_deposit_address_id}",
                    message=f"Static deposit address {static_deposit_address_id} holds {held_text} at the finalized "
                    f"block and no sweep is under way: `sweep-static-deposit-address {static_deposit_address_id}`.",
                    columns={"static address": static_deposit_address_id, "holds": held_text},
                )
            )
        findings.extend(
            ReconciliationFinding(
                problem_key=f"static_deposit_unreadable:{static_deposit_address_id}",
                message=f"A balance of static deposit address {static_deposit_address_id} could not be read.",
                columns={"static address": static_deposit_address_id, "holds": "unreadable"},
            )
            for static_deposit_address_id in sorted(unreadable_address_ids)
        )
        return ReconciliationCheckResult(
            check_name="static_deposit_balances",
            summary=f"{len(static_deposits)} static deposit addresses in {len(chain.assets)} assets at finalized block "
            f"{finalized_block_number}; {len(held_by_address_id)} hold at least a minimum sweep",
            findings=findings,
        )
