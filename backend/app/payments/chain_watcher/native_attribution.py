import asyncio

import httpx
import structlog

from app.infrastructure.evm_rpc_api.client import EVMRPCClient, build_native_transfer
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHead, BlockHeads, BlockTransactions, NativeTransfer
from app.payments.chain_watcher.models import NativeAttribution
from app.payments.chain_watcher.tables import NativeSenderScan
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.models import (
    AttributedPayment,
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
        rpc_client: EVMRPCClient,
        chain: EVMChainConfiguration,
        watched: list[WatchedDeposit],
        balances: list[DepositBalances],
        block_heads: BlockHeads,
        last_finalized: int | None,
        unfinal_payments: list[UnfinalPayment],
        unfinished_ranges: list[NativeSenderScan],
    ) -> NativeAttribution:
        """Finds who sent the native coins that raised a balance, reading only the blocks since the last look. A sweep
        can hide a payment in the newest balance (0.3 out, 0.3 in), so a deposit whose finalized total rose past what we
        credited has its finalized blocks read too. Whatever no transaction explains is recorded with no sender."""
        maximum_blocks = ChainFactsService().count_blocks_in_seconds(chain, seconds=NATIVE_ATTRIBUTION_MAXIMUM_SECONDS)
        balance_by_invoice = {balance.invoice_id: balance for balance in balances}
        native_symbol = ChainFactsService().get_native_asset(chain).symbol
        # Native coin into a token invoice's deposit is stray. A balance that could not be read shows no rise: the next
        # reading does.
        stray_rise_by_invoice = {
            deposit.invoice_id: rise
            for deposit in watched
            if (balance := balance_by_invoice.get(deposit.invoice_id)) is not None
            and balance.latest_native_balance_base_units is not None
            and deposit.latest_native_balance_base_units is not None
            and (rise := balance.latest_native_balance_base_units - deposit.latest_native_balance_base_units) > 0
        }
        selected_ranges = self.select_ranges_of_native_rises(
            watched,
            chain_key=chain.key,
            balance_by_invoice=balance_by_invoice,
            stray_rise_by_invoice=stray_rise_by_invoice,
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
            selected_ranges, key=lambda scan_range: scan_range.last_block_number - scan_range.next_block_number
        )
        new_payments, new_blocks_were_read = await self.read_next_blocks(
            endpoint,
            rpc_client=rpc_client,
            ranges=new_ranges,
            native_symbol=native_symbol,
            finalized_block_number=block_heads.finalized.number,
        )
        late_payments, late_blocks_were_read = await self.read_next_blocks(
            endpoint,
            rpc_client=rpc_client,
            ranges=unfinished_ranges,
            native_symbol=native_symbol,
            finalized_block_number=block_heads.finalized.number,
        )
        oldest_useful_block = block_heads.finalized.number - ChainFactsService().count_blocks_in_seconds(
            chain, seconds=NATIVE_ATTRIBUTION_GIVE_UP_SECONDS
        )
        stray_invoice_ids = stray_rise_by_invoice.keys() | {
            scan_range.invoice_id for scan_range in unfinished_ranges if scan_range.is_stray
        }
        return NativeAttribution(
            payments=[
                payment for payment in new_payments + late_payments if payment.invoice_id not in stray_invoice_ids
            ],
            stray_payments=self.add_unexplained_stray_native_rises(
                [payment for payment in new_payments if payment.invoice_id in stray_invoice_ids],
                stray_rise_by_invoice=stray_rise_by_invoice,
                native_symbol=native_symbol,
                latest_block=block_heads.latest,
            ),
            late_stray_payments=[payment for payment in late_payments if payment.invoice_id in stray_invoice_ids],
            unfinished_ranges=[
                scan_range
                for scan_range in unfinished_ranges + new_ranges
                if oldest_useful_block < scan_range.last_block_number >= scan_range.next_block_number
            ],
            blocks_were_read=new_blocks_were_read and late_blocks_were_read,
        )

    def choose_block_numbers(self, ranges: list[NativeSenderScan]) -> set[int]:
        """The first ``NATIVE_ATTRIBUTION_BLOCKS_PER_TICK`` blocks of the ranges, one range after another."""
        block_numbers: set[int] = set()
        for scan_range in ranges:
            for block_number in range(scan_range.next_block_number, scan_range.last_block_number + 1):
                if len(block_numbers) == NATIVE_ATTRIBUTION_BLOCKS_PER_TICK:
                    return block_numbers
                block_numbers.add(block_number)
        return block_numbers

    async def read_next_blocks(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        rpc_client: EVMRPCClient,
        ranges: list[NativeSenderScan],
        native_symbol: str,
        finalized_block_number: int,
    ) -> tuple[list[AttributedPayment], bool]:
        """The payments into the deposits in the next blocks of the ranges, which then start past those blocks. False
        when the node does not serve the blocks, the receipts and the senders' code in time: the money is credited all
        the same and a later tick reads them."""
        if not (block_numbers := self.choose_block_numbers(ranges)):
            return [], True
        try:
            async with asyncio.timeout(NATIVE_ATTRIBUTION_TIMEOUT_SECONDS):
                blocks = await endpoint.read_blocks_with_transactions(sorted(block_numbers))
                transfers = await self.keep_succeeded_native_transfers(
                    endpoint, transfers=self.list_native_transfers_into_ranges(blocks, ranges=ranges)
                )
                await rpc_client.confirm_transfers(
                    endpoint,
                    transfers={
                        build_native_transfer(transfer)
                        for transfer in transfers
                        if transfer.block_number <= finalized_block_number
                    },
                )
                senders_with_code = (
                    await endpoint.read_addresses_with_code(sorted({transfer.sender for transfer in transfers}))
                    if transfers
                    else set()
                )
        except (httpx.HTTPError, TimeoutError) as error:
            logger.warning(
                "The blocks that may name a native payment's sender could not be read; a later tick reads them",
                block_count=len(block_numbers),
                error_type=type(error).__name__,
            )
            return [], False
        for scan_range in ranges:
            while scan_range.next_block_number in block_numbers:
                scan_range.next_block_number += 1
        timestamp_by_block_number = {block.head.number: block.head.timestamp for block in blocks}
        payments = [
            AttributedPayment(
                invoice_id=next(
                    scan_range.invoice_id for scan_range in ranges if scan_range.deposit_address == transfer.recipient
                ),
                asset_symbol=native_symbol,
                transaction_hash=transfer.transaction_hash,
                log_index=-1,
                transaction_index=transfer.transaction_index,
                sender=transfer.sender,
                sender_has_code=transfer.sender in senders_with_code,
                amount_base_units=transfer.value,
                block_number=transfer.block_number,
                block_hash=transfer.block_hash,
                block_timestamp=timestamp_by_block_number[transfer.block_number],
            )
            for transfer in transfers
        ]
        return payments, True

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

    def select_ranges_of_native_rises(
        self,
        watched: list[WatchedDeposit],
        *,
        chain_key: str,
        balance_by_invoice: dict[str, DepositBalances],
        stray_rise_by_invoice: dict[str, int],
        explained_by_invoice: dict[str, int],
        last_finalized: int | None,
        block_heads: BlockHeads,
        maximum_blocks: int,
    ) -> list[NativeSenderScan]:
        """The blocks since the last reading, at most ``maximum_blocks`` back, of each deposit whose native balance rose
        at ``latest`` (a token invoice's as stray money), or whose finalized gross rose past what was credited and what
        unfinal payments explain."""
        ranges: list[NativeSenderScan] = []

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
                NativeSenderScan(
                    chain_key=chain_key,
                    invoice_id=deposit.invoice_id,
                    deposit_address=deposit.deposit_address,
                    is_stray=deposit.token_address is not None,
                    next_block_number=next_block_number,
                    last_block_number=last_block_number,
                )
            )

        for deposit in watched:
            if (balance := balance_by_invoice.get(deposit.invoice_id)) is None:
                continue
            if deposit.token_address is not None:
                if deposit.invoice_id in stray_rise_by_invoice:
                    add_range(
                        deposit,
                        read_up_to=deposit.latest_reading_block_number,
                        last_block_number=block_heads.latest.number,
                    )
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
        return ranges

    def list_native_transfers_into_ranges(
        self, blocks: list[BlockTransactions], *, ranges: list[NativeSenderScan]
    ) -> list[NativeTransfer]:
        """Every native transfer whose ``tx.to`` is a range's deposit and whose block is in that range, in block order.
        A block read for one deposit can hold an older transfer into another, which an earlier tick already counted."""
        return [
            transfer
            for block in blocks
            for transfer in block.transfers
            if any(
                scan_range.deposit_address == transfer.recipient
                and scan_range.next_block_number <= transfer.block_number <= scan_range.last_block_number
                for scan_range in ranges
            )
        ]

    async def keep_succeeded_native_transfers(
        self, endpoint: EVMRPCEndpoint, *, transfers: list[NativeTransfer]
    ) -> list[NativeTransfer]:
        """The transfers whose transaction succeeded."""
        if not transfers:
            return []
        # A reverted transaction moved nothing but still names a sender and a value: it must not become a payment
        # (it would claim another sender's refundable share, 2026-10-09).
        receipts = await endpoint.read_transaction_receipts([transfer.transaction_hash for transfer in transfers])
        if any(receipt is None for receipt in receipts):
            raise httpx.RemoteProtocolError("a fetched block's transaction has no receipt at this endpoint")
        return [
            transfer
            for transfer, receipt in zip(transfers, receipts, strict=True)
            if receipt is not None and receipt.succeeded
        ]

    def add_unexplained_stray_native_rises(
        self,
        stray_payments: list[AttributedPayment],
        *,
        stray_rise_by_invoice: dict[str, int],
        native_symbol: str,
        latest_block: BlockHead,
    ) -> list[AttributedPayment]:
        """The stray payments, plus one row with no sender at ``latest`` for each token invoice's native rise its stray
        transactions since the last reading leave unexplained. A sender found by a later tick takes its part of that row
        over."""
        # A contract's internal transfer, or a transaction in a block not read yet: no sender.
        return stray_payments + [
            AttributedPayment(
                invoice_id=invoice_id,
                asset_symbol=native_symbol,
                transaction_hash=None,
                log_index=-1,
                transaction_index=0,
                sender=None,
                sender_has_code=False,
                amount_base_units=unexplained,
                block_number=latest_block.number,
                block_hash=latest_block.hash,
                block_timestamp=latest_block.timestamp,
            )
            for invoice_id, rise in stray_rise_by_invoice.items()
            if (
                unexplained := rise
                - sum(stray.amount_base_units for stray in stray_payments if stray.invoice_id == invoice_id)
            )
            > 0
        ]
