import asyncio

import httpx
import structlog

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHeads, BlockTransactions, NativeTransfer
from app.payments.chain_watcher.models import NativeAttribution, NativeRiseSelection, NativeScanRange
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.models import (
    AttributedPayment,
    AttributedStrayPayment,
    DepositBalances,
    UnfinalPayment,
    WatchedDeposit,
)

logger = structlog.get_logger(__name__)

# Native attribution looks at most this far back for one rise (200 Polygon blocks, 1,600 Arbitrum blocks); older history
# becomes an unknown sender. Every "about N blocks" of the watcher is a time, turned into the chain's blocks with its
# `seconds_per_block`.
NATIVE_ATTRIBUTION_MAXIMUM_SECONDS = 400
# Full blocks read a tick for the newest rises, and as many again for what earlier ticks left: one batch each on most
# endpoints. Longer ranges go on next tick, since the balances of every open invoice wait for these reads.
NATIVE_ATTRIBUTION_BLOCKS_PER_TICK = 50
NATIVE_ATTRIBUTION_TIMEOUT_SECONDS = 15
# Blocks no node has served for a day never will be, and their money keeps an unknown sender.
NATIVE_ATTRIBUTION_GIVE_UP_SECONDS = 86_400


class NativeAttributionService:
    """Native attribution: which transaction sent the native coin that raised a watched deposit's balance.
    It never holds up the money: a tick reads a few blocks, and later ticks read the rest."""

    async def attribute_native_payments(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        chain: EVMChainConfiguration,
        watched: list[WatchedDeposit],
        balances: list[DepositBalances],
        block_heads: BlockHeads,
        last_finalized: int | None,
        unfinal_payments: list[UnfinalPayment],
        unfinished_ranges: list[NativeScanRange],
    ) -> NativeAttribution:
        """Finds who sent the native coins that raised a balance, reading only the blocks since the last look. A sweep
        can hide a payment in the newest balance (0.3 out, 0.3 in), so a deposit whose finalized total rose past what we
        credited has its finalized blocks read too. Whatever no transaction explains is recorded with no sender."""
        maximum_blocks = ChainFactsService().count_blocks_in_seconds(chain, seconds=NATIVE_ATTRIBUTION_MAXIMUM_SECONDS)
        balance_by_invoice = {balance.invoice_id: balance for balance in balances}
        native_symbol = ChainFactsService().get_native_asset(chain).symbol
        selection = self.select_deposits_with_native_rises(
            watched,
            balance_by_invoice=balance_by_invoice,
            explained_by_invoice=self.sum_unfinal_native_payments_by_invoice(
                unfinal_payments, native_symbol=native_symbol
            ),
            last_finalized=last_finalized,
            block_heads=block_heads,
            maximum_blocks=maximum_blocks,
        )
        # The short ranges first: a payment just seen gets its sender now, not after a long look back. What earlier ticks
        # left is read apart, so blocks no node serves cannot hold up a new payment's sender.
        new_ranges = sorted(
            selection.ranges, key=lambda scan_range: scan_range.last_block_number - scan_range.next_block_number
        )
        new_transfers = await self.read_next_blocks(endpoint, ranges=new_ranges)
        late_transfers = await self.read_next_blocks(endpoint, ranges=unfinished_ranges)
        senders_with_code = await endpoint.read_addresses_with_code(
            sorted({transfer.sender for _, _, transfer in (new_transfers or []) + (late_transfers or [])})
        )
        new_payments = self.build_payments(new_transfers or [], senders_with_code=senders_with_code)
        late_payments = self.build_payments(late_transfers or [], senders_with_code=senders_with_code)
        oldest_useful_block = block_heads.finalized.number - ChainFactsService().count_blocks_in_seconds(
            chain, seconds=NATIVE_ATTRIBUTION_GIVE_UP_SECONDS
        )
        stray_invoice_ids = {
            scan_range.invoice_id for scan_range in unfinished_ranges + new_ranges if scan_range.is_stray
        }
        return NativeAttribution(
            payments=[
                payment for payment in new_payments + late_payments if payment.invoice_id not in stray_invoice_ids
            ],
            stray_payments=self.add_unexplained_stray_native_rises(
                [
                    AttributedStrayPayment(asset_symbol=native_symbol, **payment.model_dump())
                    for payment in new_payments
                    if payment.invoice_id in stray_invoice_ids
                ],
                stray_deposit_by_invoice=selection.stray_deposit_by_invoice,
                balance_by_invoice=balance_by_invoice,
                native_symbol=native_symbol,
                block_heads=block_heads,
            ),
            late_stray_payments=[
                AttributedStrayPayment(asset_symbol=native_symbol, **payment.model_dump())
                for payment in late_payments
                if payment.invoice_id in stray_invoice_ids
            ],
            unfinished_ranges=[
                scan_range
                for scan_range in unfinished_ranges + new_ranges
                if oldest_useful_block < scan_range.last_block_number >= scan_range.next_block_number
            ],
            blocks_were_read=new_transfers is not None and late_transfers is not None,
        )

    def choose_block_numbers(self, ranges: list[NativeScanRange]) -> set[int]:
        """The first ``NATIVE_ATTRIBUTION_BLOCKS_PER_TICK`` blocks of the ranges, one range after another."""
        block_numbers: set[int] = set()
        for scan_range in ranges:
            for block_number in range(scan_range.next_block_number, scan_range.last_block_number + 1):
                if len(block_numbers) == NATIVE_ATTRIBUTION_BLOCKS_PER_TICK:
                    return block_numbers
                block_numbers.add(block_number)
        return block_numbers

    async def read_next_blocks(
        self, endpoint: EVMRPCEndpoint, *, ranges: list[NativeScanRange]
    ) -> list[tuple[str, int, NativeTransfer]] | None:
        """The transfers into the deposits in the next blocks of the ranges, which then start past those blocks, each with
        its invoice id and block time. None when the node does not serve them in time: the money is credited all the same and a later tick reads them."""
        block_numbers = self.choose_block_numbers(ranges)
        try:
            async with asyncio.timeout(NATIVE_ATTRIBUTION_TIMEOUT_SECONDS):
                transfers = await self.keep_succeeded_native_transfers(
                    endpoint,
                    transfers=self.collect_native_transfers_into_ranges(
                        await endpoint.read_blocks_with_transactions(sorted(block_numbers)), ranges=ranges
                    ),
                )
        except (httpx.HTTPError, TimeoutError) as error:
            logger.warning(
                "The blocks that may name a native payment's sender could not be read; a later tick reads them",
                block_count=len(block_numbers),
                error=str(error) or type(error).__name__,
            )
            return None
        for scan_range in ranges:
            while scan_range.next_block_number in block_numbers:
                scan_range.next_block_number += 1
        return transfers

    def sum_unfinal_native_payments_by_invoice(
        self, unfinal_payments: list[UnfinalPayment], *, native_symbol: str
    ) -> dict[str, int]:
        """Per invoice, the native base units its recorded payment rows not final yet already explain."""
        explained_by_invoice: dict[str, int] = {}
        for unfinal_payment in unfinal_payments:
            if unfinal_payment.asset_symbol == native_symbol:
                explained_by_invoice[unfinal_payment.invoice_id] = (
                    explained_by_invoice.get(unfinal_payment.invoice_id, 0) + unfinal_payment.amount_base_units
                )
        return explained_by_invoice

    def select_deposits_with_native_rises(
        self,
        watched: list[WatchedDeposit],
        *,
        balance_by_invoice: dict[str, DepositBalances],
        explained_by_invoice: dict[str, int],
        last_finalized: int | None,
        block_heads: BlockHeads,
        maximum_blocks: int,
    ) -> NativeRiseSelection:
        """The deposits whose native balance rose at ``latest`` (a token invoice's as stray money), or whose finalized
        gross rose past what was credited and what unfinal payments explain, each with the blocks since the last
        reading, at most ``maximum_blocks`` back."""
        ranges: list[NativeScanRange] = []
        stray_deposit_by_invoice: dict[str, WatchedDeposit] = {}

        def add_range(deposit: WatchedDeposit, *, read_up_to: int | None, last_block_number: int) -> None:
            oldest_block = last_block_number - maximum_blocks + 1
            next_block_number = max(oldest_block, read_up_to + 1) if read_up_to is not None else oldest_block
            if (
                ranges
                and ranges[-1].invoice_id == deposit.invoice_id
                and ranges[-1].next_block_number <= last_block_number
            ):
                # The finalized blocks run into the newest ones: one range, so no block is read twice.
                ranges[-1].next_block_number = min(ranges[-1].next_block_number, next_block_number)
                return
            ranges.append(
                NativeScanRange(
                    invoice_id=deposit.invoice_id,
                    deposit_address=deposit.deposit_address,
                    is_stray=deposit.token_address is not None,
                    next_block_number=next_block_number,
                    last_block_number=last_block_number,
                )
            )

        for deposit in watched:
            balance = balance_by_invoice.get(deposit.invoice_id)
            if balance is None:
                continue
            if deposit.token_address is not None:
                if (
                    balance.latest_native_balance_base_units is not None
                    and deposit.latest_native_balance_base_units is not None
                    and balance.latest_native_balance_base_units > deposit.latest_native_balance_base_units
                ):
                    add_range(
                        deposit,
                        read_up_to=deposit.latest_reading_block_number,
                        last_block_number=block_heads.latest.number,
                    )
                    stray_deposit_by_invoice[deposit.invoice_id] = deposit
                continue
            if balance.latest_balance_base_units > deposit.latest_balance_base_units:
                add_range(
                    deposit,
                    read_up_to=deposit.latest_reading_block_number,
                    last_block_number=block_heads.latest.number,
                )
            unexplained_finalized_rise = (
                balance.finalized_balance_base_units
                + deposit.swept_base_units
                - deposit.received_base_units
                - explained_by_invoice.get(deposit.invoice_id, 0)
            )
            if unexplained_finalized_rise > 0:
                add_range(deposit, read_up_to=last_finalized, last_block_number=block_heads.finalized.number)
        return NativeRiseSelection(ranges=ranges, stray_deposit_by_invoice=stray_deposit_by_invoice)

    def collect_native_transfers_into_ranges(
        self, blocks: list[BlockTransactions], *, ranges: list[NativeScanRange]
    ) -> list[tuple[str, int, NativeTransfer]]:
        """Every native transfer whose ``tx.to`` is a range's deposit and whose block is in that range, in block order,
        with that range's invoice id and the block time. A block read for one deposit can hold an older transfer into another, which an earlier tick already counted."""
        transfers: list[tuple[str, int, NativeTransfer]] = []
        for block in blocks:
            for transfer in block.transfers:
                invoice_id = next(
                    (
                        scan_range.invoice_id
                        for scan_range in ranges
                        if scan_range.deposit_address == transfer.recipient
                        and scan_range.next_block_number <= transfer.block_number <= scan_range.last_block_number
                    ),
                    None,
                )
                if invoice_id is None:
                    continue
                transfers.append((invoice_id, block.head.timestamp, transfer))
        return transfers

    def build_payments(
        self, transfers: list[tuple[str, int, NativeTransfer]], *, senders_with_code: set[str]
    ) -> list[AttributedPayment]:
        return [
            AttributedPayment(
                invoice_id=invoice_id,
                transaction_hash=transfer.transaction_hash,
                log_index=-1,
                transaction_index=transfer.transaction_index,
                sender=transfer.sender,
                sender_has_code=transfer.sender in senders_with_code,
                amount_base_units=transfer.value,
                block_number=transfer.block_number,
                block_hash=transfer.block_hash,
                block_timestamp=block_timestamp,
            )
            for invoice_id, block_timestamp, transfer in transfers
        ]

    async def keep_succeeded_native_transfers(
        self, endpoint: EVMRPCEndpoint, *, transfers: list[tuple[str, int, NativeTransfer]]
    ) -> list[tuple[str, int, NativeTransfer]]:
        """The transfers whose transaction succeeded; no read when there are none."""
        if not transfers:
            return transfers
        # A reverted transaction moved nothing but still names a sender and a value: it must not become a payment
        # (it would claim another sender's refundable share, 2026-10-09).
        receipts = await endpoint.read_transaction_receipts([transfer.transaction_hash for _, _, transfer in transfers])
        if any(receipt is None for receipt in receipts):
            raise httpx.RemoteProtocolError("a fetched block's transaction has no receipt at this endpoint")
        return [
            transfer
            for transfer, receipt in zip(transfers, receipts, strict=True)
            if receipt is not None and receipt.succeeded
        ]

    def add_unexplained_stray_native_rises(
        self,
        stray_payments: list[AttributedStrayPayment],
        *,
        stray_deposit_by_invoice: dict[str, WatchedDeposit],
        balance_by_invoice: dict[str, DepositBalances],
        native_symbol: str,
        block_heads: BlockHeads,
    ) -> list[AttributedStrayPayment]:
        """The stray payments, plus one row with no sender at ``latest`` for each token invoice's native rise its stray
        transactions since the last reading leave unexplained. A sender found by a later tick takes its part of that row
        over."""
        stray_payments = list(stray_payments)
        for invoice_id, deposit in stray_deposit_by_invoice.items():
            latest_native_balance = balance_by_invoice[invoice_id].latest_native_balance_base_units or 0
            rise = latest_native_balance - (deposit.latest_native_balance_base_units or 0)
            explained = sum(stray.amount_base_units for stray in stray_payments if stray.invoice_id == invoice_id)
            if rise > explained:
                # A contract's internal transfer, or a transaction in a block not read yet: no sender.
                stray_payments.append(
                    AttributedStrayPayment(
                        invoice_id=invoice_id,
                        asset_symbol=native_symbol,
                        transaction_hash=None,
                        log_index=-1,
                        transaction_index=0,
                        sender=None,
                        sender_has_code=False,
                        amount_base_units=rise - explained,
                        block_number=block_heads.latest.number,
                        block_hash=block_heads.latest.hash,
                        block_timestamp=block_heads.latest.timestamp,
                    )
                )
        return stray_payments
