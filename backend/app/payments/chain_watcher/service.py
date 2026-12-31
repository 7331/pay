"""One round of watching an EVM chain: read new blocks, credit payments, close invoices, look again at old deposits,
then move sweeps and refunds one step. A round uses one node, and if anything fails the next round uses another.
Balances wait until every past sweep is read, because money already swept out would look like it never came."""

import asyncio
from datetime import UTC, datetime
import functools
from itertools import batched

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.evm_rpc_api import multicall3_codec
from app.infrastructure.evm_rpc_api.client import build_token_transfer
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import (
    BlockHead,
    BlockHeads,
    LogEntry,
    TransactionReceipt,
)
from app.infrastructure.postgres.client import SessionFactory
from app.payments.chain_watcher.enums import CursorStream
from app.payments.chain_watcher.native_attribution import NativeAttributionService
from app.payments.chain_watcher.operator_alert_checks import OperatorAlertChecks
from app.payments.chain_watcher.repository import ChainWatcherRepository
from app.payments.chain_watcher.rescan_service import DepositRescanService
from app.payments.chain_watcher.static_deposit_scan_service import StaticDepositScanService
from app.payments.chain_watcher.transfer_logs import (
    ADDRESSES_PER_LOG_FILTER,
    MINIMUM_LOG_RANGE_BLOCKS,
    build_chain_transfer,
    build_transfer_topics,
    find_canonical_payments,
    list_canonical_senders,
    read_topic_address,
    select_watched_transfers,
    split_into_payments_and_stray_payments,
)
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.chain_readings_service import ChainReadingsService
from app.payments.invoices.models import (
    CanonicalTransactionPayments,
    DepositBalances,
    UnfinalPayment,
    WatchedDeposit,
)
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.configuration import LOCAL_FORK_CHAIN_KEYS
from app.payments.settlements.runner_service import SettlementRunner

logger = structlog.get_logger(__name__)

# The widest log read an endpoint starts with. The endpoints' own caps differ (chains.toml, measured 2026-10-12:
# dRPC's free plan 101 blocks, Tenderly and QuickNode 10,000), so a range that is too large is halved while ticks stay
# on that endpoint (`narrow_log_range`; it doubles back after LOG_RANGE_WIDEN_AFTER_CLEAN_READS clean reads), down to
# MINIMUM_LOG_RANGE_BLOCKS; one at or under it that is still too large fails the tick over to an endpoint that takes
# wider ranges. At the tip a tick reads a few blocks, so it fails over at once there, as any failed read did before
# 2026-10-12.
LOG_RANGE_BLOCKS = 2_000
LOG_RANGES_PER_TICK = 5
TICK_TIMEOUT_SECONDS = 90
# A node whose newest block is older than this stopped following the chain: 30 Polygon blocks, 240 Arbitrum blocks. When
# every node is this old no tick completes, nothing expires, and the API alerts the operator that the watcher is silent.
# A chain that makes no block for a while only waits: there is nothing new to credit.
MAXIMUM_HEAD_AGE_SECONDS = 60
# Transfer log reads in flight at once for one range, one per chunk of ADDRESSES_PER_LOG_FILTER deposits: about 2,100
# open invoices make 21 filters a range, read one after another before 2026-10-13. Kept small because the free public
# endpoints rate limit per IP (dRPC: 120,000 compute units a minute, chains.toml) and a rate limited read fails the
# tick over.
CONCURRENT_TRANSFER_LOG_READS = 4
# A narrowed log range doubles back towards LOG_RANGE_BLOCKS after this many reads in a row pass, so one timeout (counted
# as a range problem) does not keep a catch-up at 100 blocks for as long as ticks stay on the endpoint (2026-10-13).
LOG_RANGE_WIDEN_AFTER_CLEAN_READS = 50
# Every "about N blocks" of the watcher is a time, turned into the chain's blocks with its `seconds_per_block`:
# 2 s Polygon blocks and 0.25 s Arbitrum blocks mean the same span.
# Both log streams read the last this many seconds of finalized blocks again every tick (2026-10-13). dRPC and Pocket
# answered a read near the tip with fewer logs than were there and no error (and dRPC clamped a `toBlock` past its
# head), which the spec forbids ("Clients MUST NOT clamp the range to the head block or return a partial result",
# https://github.com/ethereum/execution-apis, src/eth/filter.yaml), and nothing else rereads a final block's
# DepositSwept or Transfer logs. 64 s is 32 Polygon blocks past finality (2-5 s behind `latest`,
# https://docs.polygon.technology/pos/concepts/finality/finality/), so a read reaches back about 35 blocks, inside
# publicnode's 98-block log window (chains.toml). Rereading is harmless: payments, stray payments and DepositSwept
# events are inserted once per transaction and log index, and only a new row has an effect (an event, a refund).
FINALIZED_REREAD_SECONDS = 64
# The transfer reads start from the last finalized block, so a reorg that re-mines a transfer is read again; where
# `finalized` trails `latest` by 15 minutes (Arbitrum, about 4,000 blocks) that would reread them all every tick and,
# on an endpoint that takes 100 blocks a read, never reach `latest`. The start is therefore at most this far behind the
# transfer cursor (60 Polygon blocks, past its 2 to 5 s finality). A transfer a deeper reorg mines behind the cursor is
# found by the rescan at the finalized block as money with no sender, never lost.
UNFINAL_TRANSFER_REREAD_MAXIMUM_SECONDS = 120


class TransferLogReadBatch:
    """One range's concurrent Transfer log reads: stops starting new chunks once any chunk says the range is too
    large, while keeping chunk order."""

    def __init__(self, chunks: list[tuple[str, ...]]) -> None:
        self.pending_chunks = iter(enumerate(chunks))
        self.results: list[list[LogEntry]] = [[] for _ in chunks]
        self.range_is_too_large = False


class ChainWatcherService:
    def __init__(
        self,
        *,
        chain: EVMChainConfiguration,
        settlement_runner: SettlementRunner,
        session_factory: SessionFactory,
        redis: Redis,
        wiring: InvoiceWiring,
        operator_alert_checks: OperatorAlertChecks,
        deposit_rescan_service: DepositRescanService,
        static_deposit_scan_service: StaticDepositScanService,
    ) -> None:
        self.chain = chain
        self.static_deposit_scan_service = static_deposit_scan_service
        self.operator_alert_checks = operator_alert_checks
        self.deposit_rescan_service = deposit_rescan_service
        self.rpc_client = wiring.rpc_clients[chain.key]
        self.factory_client = wiring.factory_clients[chain.key]
        self.settlement_runner = settlement_runner
        self.session_factory = session_factory
        self.redis = redis
        self.wiring = wiring
        # The log range narrowed on `log_range_rpc_url`, kept while ticks stay on that endpoint so a catch-up does not
        # rediscover its cap every tick (dRPC: 5 reads a tick that were too large, 2026-10-12); reset when the endpoint
        # changes.
        self.log_range_blocks = LOG_RANGE_BLOCKS
        self.log_range_rpc_url: str | None = None
        self.clean_log_reads_since_narrowed = 0
        self.reread_blocks = ChainFactsService().count_blocks_in_seconds(chain, seconds=FINALIZED_REREAD_SECONDS)
        self.native_attribution_service = NativeAttributionService()

    def readings_on(self, session: AsyncSession) -> ChainReadingsService:
        return ChainReadingsService(session, redis=self.redis, wiring=self.wiring)

    async def run_tick(self) -> bool:
        """One tick; False when more work waits (the loop then starts the next at once)."""
        endpoint = self.rpc_client.endpoint_for_tick()
        with structlog.contextvars.bound_contextvars(chain_key=self.chain.key):
            try:
                async with asyncio.timeout(TICK_TIMEOUT_SECONDS):
                    caught_up = await self.run_tick_on(endpoint)
            except Exception:
                # The process loop logs the failure with its traceback; the next tick uses the next endpoint.
                self.rpc_client.fail_over()
                raise
            await self.operator_alert_checks.after_completed_tick(
                static_deposit_scan_findings=self.static_deposit_scan_service.find_slow_pass_findings()
            )
            return caught_up

    async def run_tick_on(self, endpoint: EVMRPCEndpoint) -> bool:
        if endpoint.rpc_url != self.log_range_rpc_url:
            self.log_range_rpc_url = endpoint.rpc_url
            self.log_range_blocks = LOG_RANGE_BLOCKS
            self.clean_log_reads_since_narrowed = 0
        block_heads = await endpoint.read_block_heads()
        if self.is_head_too_old(block_heads.latest):
            raise httpx.RemoteProtocolError(
                f"RPC endpoint {self.rpc_client.current_endpoint_index}: its newest block, "
                f"{block_heads.latest.number}, is over {MAXIMUM_HEAD_AGE_SECONDS} s old"
            )
        cursors = await self.read_or_start_cursors(block_heads)
        last_finalized = cursors.get(CursorStream.FINALIZED_HEAD)
        if last_finalized is not None and block_heads.finalized.number < last_finalized:
            logger.warning(
                "The endpoint's finalized block is below the last one applied; tick skipped",
                finalized_block_number=block_heads.finalized.number,
                last_applied_block_number=last_finalized,
            )
            return True
        block_heads = await self.rpc_client.agree_on_finalized_block(
            endpoint, block_heads=block_heads, lowest_block_number=last_finalized
        )
        swept_caught_up = await self.ingest_deposit_swept_logs(
            endpoint,
            last_block_number=cursors[CursorStream.DEPOSIT_SWEPT_LOGS],
            target_block_number=block_heads.finalized.number,
        )
        async with self.session_factory() as session:
            watched = await self.readings_on(session).list_watched_deposits(self.chain.key)
        # Transfer logs are read again from the last applied finalized block on: a reorg can re-mine a transfer (or
        # mine a new one) in a block the cursor already passed, and each block is then read once more while final
        # (2026-10-09). On Polygon that is the 2-3 blocks finality trails `latest` by, on Arbitrum at most
        # UNFINAL_TRANSFER_REREAD_MAXIMUM_SECONDS of the 15 minutes. The last FINALIZED_REREAD_SECONDS of finalized
        # blocks are read again on top (2026-10-13).
        token_cursor = cursors[CursorStream.TOKEN_TRANSFER_LOGS]
        transfers_caught_up = await self.ingest_token_transfers(
            endpoint,
            watched=watched,
            scan_cursor_block_number=token_cursor,
            last_block_number=max(
                min(
                    token_cursor,
                    last_finalized if last_finalized is not None else token_cursor,
                    block_heads.finalized.number,
                ),
                token_cursor
                - ChainFactsService().count_blocks_in_seconds(
                    self.chain, seconds=UNFINAL_TRANSFER_REREAD_MAXIMUM_SECONDS
                ),
            ),
            target_block_number=block_heads.latest.number,
            finalized_block_number=block_heads.finalized.number,
        )
        if not swept_caught_up:
            return False
        balances = await self.read_balances(endpoint, watched=watched, block_heads=block_heads)
        async with self.session_factory() as session:
            unfinal_payments = await self.readings_on(session).list_unfinal_payments(
                self.chain.key, up_to_block_number=block_heads.finalized.number
            )
            unfinished_native_ranges = await ChainWatcherRepository(session=session).list_native_scan_ranges(
                self.chain.key
            )
        native_attribution = await self.native_attribution_service.attribute_native_payments(
            endpoint,
            rpc_client=self.rpc_client,
            chain=self.chain,
            watched=watched,
            balances=balances,
            block_heads=block_heads,
            last_finalized=last_finalized,
            unfinal_payments=unfinal_payments,
            unfinished_ranges=unfinished_native_ranges,
        )
        await self.settle_payment_finality(endpoint, block_heads=block_heads, unfinal=unfinal_payments)
        async with self.session_factory() as session, session.begin():
            readings = self.readings_on(session)
            await readings.record_payments(
                native_attribution.payments,
                finalized_block_number=block_heads.finalized.number,
            )
            await readings.record_stray_payments(
                native_attribution.stray_payments,
                finalized_block_number=block_heads.finalized.number,
            )
            await readings.record_late_stray_payments(
                native_attribution.late_stray_payments,
                finalized_block_number=block_heads.finalized.number,
            )
            await readings.apply_balances(
                self.chain.key, balances=balances, finalized=block_heads.finalized, latest=block_heads.latest
            )
            await readings.refund_excess_of_closed_invoices(native_attribution.payments)
            await readings.expire_unpaid_invoices(self.chain.key, latest=block_heads.latest)
            repository = ChainWatcherRepository(session=session)
            await repository.replace_native_scan_ranges(self.chain.key, ranges=native_attribution.unfinished_ranges)
            await repository.write_cursor(
                self.chain.key, stream_name=CursorStream.FINALIZED_HEAD, last_block_number=block_heads.finalized.number
            )
        await self.deposit_rescan_service.rescan_when_due(endpoint, block_heads=block_heads)
        await self.static_deposit_scan_service.scan_when_due(endpoint, block_heads=block_heads)
        await self.operator_alert_checks.maintain_operator_keys(endpoint, block_heads=block_heads)
        if not await self.settlement_runner.advance_operations(
            self.chain.key, endpoint=endpoint, block_heads=block_heads
        ):
            # This node reads but does not send or estimate: the tick stands, the next one uses another node.
            self.rpc_client.fail_over()
        async with self.session_factory() as session, session.begin():
            await self.readings_on(session).redecide_deferred_automatic_refunds(self.chain.key)
        if not native_attribution.blocks_were_read and endpoint is self.rpc_client.endpoint_for_tick():
            # This node reads balances but not whole blocks: the tick stands, the next one uses another node.
            self.rpc_client.fail_over()
        return transfers_caught_up

    def is_head_too_old(self, head: BlockHead) -> bool:
        """Whether the node stopped following the chain. Never on a local fork: its clock stays behind by the age of the
        block it was forked at."""
        return (
            self.chain.key not in LOCAL_FORK_CHAIN_KEYS
            and datetime.now(UTC).timestamp() - head.timestamp > MAXIMUM_HEAD_AGE_SECONDS
        )

    async def read_or_start_cursors(self, block_heads: BlockHeads) -> dict[CursorStream, int]:
        """The log cursors; on a chain's first tick they start at the current heads (no invoice exists before)."""
        async with self.session_factory() as session, session.begin():
            repository = ChainWatcherRepository(session=session)
            cursors = await repository.read_cursors(self.chain.key)
            starting_points = {
                CursorStream.DEPOSIT_SWEPT_LOGS: block_heads.finalized.number,
                CursorStream.TOKEN_TRANSFER_LOGS: block_heads.latest.number,
            }
            for stream_name, block_number in starting_points.items():
                if stream_name not in cursors:
                    await repository.write_cursor(
                        self.chain.key, stream_name=stream_name, last_block_number=block_number
                    )
                    cursors[stream_name] = block_number
        return cursors

    async def ingest_deposit_swept_logs(
        self, endpoint: EVMRPCEndpoint, *, last_block_number: int, target_block_number: int
    ) -> bool:
        """Read DepositSwept up to the finalized block, a few ranges per tick, the last
        ``FINALIZED_REREAD_SECONDS`` of them again; True once caught up."""
        # Back from the cursor, not the head: a tick that ran late (finalized moved past the reread) still reads its
        # predecessor's last blocks again.
        from_block = max(min(last_block_number, target_block_number) - self.reread_blocks, -1) + 1
        ranges_read = 0
        while ranges_read < LOG_RANGES_PER_TICK and from_block <= target_block_number:
            to_block = min(target_block_number, from_block + self.log_range_blocks - 1)
            if (
                events := await self.factory_client.read_deposit_swept_events(
                    endpoint, from_block=from_block, to_block=to_block
                )
            ) is None:
                self.narrow_log_range(
                    stream_name=CursorStream.DEPOSIT_SWEPT_LOGS, from_block=from_block, to_block=to_block
                )
                continue
            self.widen_log_range_after_clean_read()
            if events:
                # A sweep adds to what its deposit received, so an invented one would pay an invoice.
                transaction_hashes = sorted({event.transaction_hash for event in events})
                await self.rpc_client.confirm_answer(
                    endpoint,
                    answer=events,
                    read=functools.partial(
                        self.factory_client.read_deposit_swept_events_of_transactions,
                        transaction_hashes=transaction_hashes,
                    ),
                    subject="sweeps",
                )
            async with self.session_factory() as session, session.begin():
                await self.readings_on(session).record_deposit_sweep_events(self.chain.key, events=events)
                await ChainWatcherRepository(session=session).write_cursor(
                    self.chain.key, stream_name=CursorStream.DEPOSIT_SWEPT_LOGS, last_block_number=to_block
                )
            from_block = to_block + 1
            ranges_read += 1
        if from_block <= target_block_number:
            logger.info(
                "The watcher is behind the chain; reading more logs before applying balances",
                stream_name=CursorStream.DEPOSIT_SWEPT_LOGS.value,
                last_block_number=from_block - 1,
                target_block_number=target_block_number,
            )
            return False
        return True

    async def ingest_token_transfers(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        watched: list[WatchedDeposit],
        scan_cursor_block_number: int,
        last_block_number: int,
        target_block_number: int,
        finalized_block_number: int,
    ) -> bool:
        """Records token money sent to the watched deposits, from Transfer logs, and says whether it caught up. When the
        newest blocks cannot be read it stops at the finalized block and reads them next tick, since a node behind a
        load balancer can be a block or two late."""
        # One filter per chunk of deposits names every configured token, so the log reads per tick do not grow with
        # the asset count (10 on Polygon, 2026-10-11); a transfer in the deposit's own token is a payment, one in any
        # other configured token a stray payment that never counts (INC-001, 2026-10-11).
        deposit_by_address = {deposit.deposit_address.lower(): deposit for deposit in watched}
        asset_symbol_by_token = {
            asset.token_address.lower(): asset.symbol for asset in self.chain.assets if asset.token_address is not None
        }
        token_addresses = sorted(asset_symbol_by_token)
        deposit_addresses = sorted(deposit_by_address) if token_addresses else []
        # Back from the cursor, as for DepositSwept above.
        from_block = (
            max(
                last_block_number - self.reread_blocks,
                scan_cursor_block_number - (LOG_RANGES_PER_TICK - 1) * self.log_range_blocks,
                -1,
            )
            + 1
        )
        ranges_read = 0
        while ranges_read < LOG_RANGES_PER_TICK and from_block <= target_block_number:
            to_block = min(target_block_number, from_block + self.log_range_blocks - 1)
            # Every chunk's logs are read before anything is written, so a chunk that is too large rereads the whole range.
            try:
                log_entries = await self.read_transfer_logs(
                    endpoint,
                    token_addresses=token_addresses,
                    deposit_addresses=deposit_addresses,
                    from_block=from_block,
                    to_block=to_block,
                )
            except httpx.RemoteProtocolError as error:
                # The node answered with an error, such as a block past its head. A timeout or an HTTP error status fails
                # the tick over to the next node, and so does a first read with no finalized block left to read.
                if to_block <= finalized_block_number or (ranges_read == 0 and from_block > finalized_block_number):
                    raise
                logger.info(
                    "Transfer logs above the finalized block are unreadable; the reads stop at finalized this tick",
                    to_block_number=to_block,
                    finalized_block_number=finalized_block_number,
                    error=str(error),
                )
                target_block_number = finalized_block_number
                continue
            if log_entries is None:
                self.narrow_log_range(
                    stream_name=CursorStream.TOKEN_TRANSFER_LOGS, from_block=from_block, to_block=to_block
                )
                # Only trim blocks already scanned. Reserve one remaining range for new blocks even when the endpoint
                # narrows to 100; the combined finalized/unfinal reread must not consume every tick.
                from_block = max(
                    from_block,
                    scan_cursor_block_number
                    + 1
                    - max(LOG_RANGES_PER_TICK - ranges_read - 1, 0) * self.log_range_blocks,
                )
                continue
            self.widen_log_range_after_clean_read()
            watched_transfers = select_watched_transfers(
                log_entries, deposit_by_address=deposit_by_address, asset_symbol_by_token=asset_symbol_by_token
            )
            await self.rpc_client.confirm_transfers(
                endpoint,
                transfers={
                    build_token_transfer(entry)
                    for _, entry in watched_transfers
                    if entry.block_number <= finalized_block_number
                },
            )
            if watched_transfers:
                # A log entry has no block time (`blockTimestamp` is optional in the execution-apis Log schema), so the
                # heads of the blocks holding a transfer are read; finality rewrites it if a reorg moves the transfer.
                transfer_block_numbers = sorted({entry.block_number for _, entry in watched_transfers})
                timestamp_by_block_number = {
                    head.number: head.timestamp
                    for head in await endpoint.read_block_heads_by_number(transfer_block_numbers)
                }
                senders_with_code = await endpoint.read_addresses_with_code(
                    sorted({read_topic_address(entry.topics[1]) for _, entry in watched_transfers})
                )
                payments, stray_payments = split_into_payments_and_stray_payments(
                    watched_transfers,
                    timestamp_by_block_number=timestamp_by_block_number,
                    senders_with_code=senders_with_code,
                    asset_symbol_by_token=asset_symbol_by_token,
                )
            else:
                payments, stray_payments = [], []
            async with self.session_factory() as session, session.begin():
                if payments or stray_payments:
                    readings = self.readings_on(session)
                    await readings.record_payments(payments, finalized_block_number=finalized_block_number)
                    await readings.record_stray_payments(stray_payments, finalized_block_number=finalized_block_number)
                await ChainWatcherRepository(session=session).write_cursor(
                    self.chain.key,
                    stream_name=CursorStream.TOKEN_TRANSFER_LOGS,
                    last_block_number=to_block,
                )
            from_block = to_block + 1
            ranges_read += 1
        return from_block > target_block_number

    async def read_transfer_logs(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        token_addresses: list[str],
        deposit_addresses: list[str],
        from_block: int,
        to_block: int,
    ) -> list[LogEntry] | None:
        """One range's Transfer logs, one filter per ``ADDRESSES_PER_LOG_FILTER`` deposits in chunk order, at most
        ``CONCURRENT_TRANSFER_LOG_READS`` in flight. None when the range is too large for any chunk, also when another
        chunk's read failed: a 429 must not fail the tick over instead of narrowing (2026-10-13)."""
        if not deposit_addresses:
            return []
        chunks = list(batched(deposit_addresses, ADDRESSES_PER_LOG_FILTER, strict=False))
        batch = TransferLogReadBatch(chunks)

        async def run_worker() -> None:
            while not batch.range_is_too_large:
                if (next_item := next(batch.pending_chunks, None)) is None:
                    return
                chunk_index, deposit_chunk = next_item
                log_entries = await endpoint.read_logs(
                    addresses=token_addresses,
                    topics=build_transfer_topics(deposit_chunk),
                    from_block=from_block,
                    to_block=to_block,
                )
                if log_entries is None:
                    batch.range_is_too_large = True
                    return
                batch.results[chunk_index] = log_entries

        worker_count = min(CONCURRENT_TRANSFER_LOG_READS, len(chunks))
        try:
            async with asyncio.TaskGroup() as task_group:
                for _ in range(worker_count):
                    task_group.create_task(run_worker())
        except ExceptionGroup as failed_reads:
            if not batch.range_is_too_large:
                raise failed_reads.exceptions[0] from None
        if batch.range_is_too_large:
            return None
        return [entry for chunk_entries in batch.results for entry in chunk_entries]

    def narrow_log_range(self, *, stream_name: CursorStream, from_block: int, to_block: int) -> None:
        """Halve the range, not below ``MINIMUM_LOG_RANGE_BLOCKS``, while ticks stay on this endpoint and
        until enough clean reads widen it again (``widen_log_range_after_clean_read``); a range at or under it
        raises, failing the tick so the next one fails over (2026-10-12)."""
        if (range_blocks := to_block - from_block + 1) <= MINIMUM_LOG_RANGE_BLOCKS:
            raise httpx.RemoteProtocolError(f"eth_getLogs: a range of {range_blocks} blocks is too large")
        self.log_range_blocks = max(range_blocks // 2, MINIMUM_LOG_RANGE_BLOCKS)
        self.clean_log_reads_since_narrowed = 0
        logger.info(
            "An eth_getLogs range is too large for the endpoint; reading half of it while ticks stay on this endpoint",
            stream_name=stream_name.value,
            from_block_number=from_block,
            range_blocks=range_blocks,
            next_range_blocks=self.log_range_blocks,
        )

    def widen_log_range_after_clean_read(self) -> None:
        """Count a passed log read; after ``LOG_RANGE_WIDEN_AFTER_CLEAN_READS`` in a row a narrowed range doubles, up
        to ``LOG_RANGE_BLOCKS`` (one that is too large halves it again)."""
        if self.log_range_blocks >= LOG_RANGE_BLOCKS:
            return
        self.clean_log_reads_since_narrowed += 1
        if self.clean_log_reads_since_narrowed >= LOG_RANGE_WIDEN_AFTER_CLEAN_READS:
            self.log_range_blocks = min(self.log_range_blocks * 2, LOG_RANGE_BLOCKS)
            self.clean_log_reads_since_narrowed = 0

    async def read_balances(
        self, endpoint: EVMRPCEndpoint, *, watched: list[WatchedDeposit], block_heads: BlockHeads
    ) -> list[DepositBalances]:
        """Each deposit's own asset at the finalized block and at ``latest``; a token invoice's deposit also its native
        balance at ``latest`` (stray native money, INC-001). At most two calls a deposit at ``latest`` whatever the
        asset count: stray tokens are seen in the Transfer logs, which already name every token."""
        own_asset_calls = [
            multicall3_codec.encode_balance_call(deposit.deposit_address, token_address=deposit.token_address)
            for deposit in watched
        ]
        if not own_asset_calls:
            return []
        token_deposits = [deposit for deposit in watched if deposit.token_address is not None]
        native_calls = [
            multicall3_codec.encode_native_balance_call(deposit.deposit_address) for deposit in token_deposits
        ]
        finalized_results = await endpoint.aggregate3(own_asset_calls, block_hash=block_heads.finalized.hash)
        await self.rpc_client.confirm_balances(
            endpoint, calls=own_asset_calls, results=finalized_results, block_hash=block_heads.finalized.hash
        )
        latest_all_results = await endpoint.aggregate3(
            own_asset_calls + native_calls, block_hash=block_heads.latest.hash
        )
        latest_results = latest_all_results[: len(own_asset_calls)]
        latest_native_balance_by_invoice = {
            deposit.invoice_id: multicall3_codec.decode_uint256(result.return_data)
            for deposit, result in zip(token_deposits, latest_all_results[len(own_asset_calls) :], strict=True)
            if result.succeeded
        }
        balances: list[DepositBalances] = []
        for deposit, finalized_result, latest_result in zip(watched, finalized_results, latest_results, strict=True):
            if not (finalized_result.succeeded and latest_result.succeeded):
                continue
            if deposit.token_address is not None and deposit.invoice_id not in latest_native_balance_by_invoice:
                # Applying the reading without its native balance would move the block the next native scan starts
                # from past a rise it never matched, leaving that money with no sender (2026-10-12).
                continue
            balances.append(
                DepositBalances(
                    invoice_id=deposit.invoice_id,
                    finalized_balance_base_units=multicall3_codec.decode_uint256(finalized_result.return_data),
                    latest_balance_base_units=multicall3_codec.decode_uint256(latest_result.return_data),
                    latest_native_balance_base_units=latest_native_balance_by_invoice.get(deposit.invoice_id),
                )
            )
        return balances

    async def settle_payment_finality(
        self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads, unfinal: list[UnfinalPayment]
    ) -> None:
        """Makes payments final once their block is. A reorganised chain can move a payment to another block or
        position, so a payment that moved is written again from its receipt, and dropped when its transaction is gone or
        failed."""
        finalized_number = block_heads.finalized.number
        async with self.session_factory() as session:
            unfinal_stray = await self.readings_on(session).list_unfinal_stray_payments(
                self.chain.key, up_to_block_number=finalized_number
            )
        if not unfinal and not unfinal_stray:
            return
        block_numbers = sorted({row.block_number for row in unfinal + unfinal_stray})
        canonical_heads = {head.number: head for head in await endpoint.read_block_heads_by_number(block_numbers)}
        confirmed_payments, canonical_payment_transactions, _ = await self.resolve_finality(
            unfinal, endpoint=endpoint, canonical_heads=canonical_heads, finalized_number=finalized_number
        )
        confirmed_stray, canonical_stray_transactions, dropped_stray_payment_ids = await self.resolve_finality(
            unfinal_stray, endpoint=endpoint, canonical_heads=canonical_heads, finalized_number=finalized_number
        )
        async with self.session_factory() as session, session.begin():
            readings = self.readings_on(session)
            # A payment row with no transaction whose block left the chain stays as it is (none is written today).
            await readings.settle_payment_finality(
                confirmed=confirmed_payments,
                canonical_transactions=canonical_payment_transactions,
            )
            await readings.settle_stray_payment_finality(
                confirmed=confirmed_stray,
                canonical_transactions=canonical_stray_transactions,
                dropped_stray_payment_ids=dropped_stray_payment_ids,
            )

    async def resolve_finality(
        self,
        unfinal: list[UnfinalPayment],
        *,
        endpoint: EVMRPCEndpoint,
        canonical_heads: dict[int, BlockHead],
        finalized_number: int,
    ) -> tuple[dict[int, BlockHead], list[CanonicalTransactionPayments], list[int]]:
        rows_by_transaction: dict[tuple[str, str, str], list[UnfinalPayment]] = {}
        confirmed: dict[int, BlockHead] = {}
        rows_off_chain: list[int] = []

        def is_at_canonical_block(payment: UnfinalPayment) -> bool:
            head = canonical_heads.get(payment.block_number)
            return head is not None and head.hash == payment.block_hash

        def confirm_in_place(payment: UnfinalPayment) -> None:
            confirmed[payment.payment_id] = canonical_heads[payment.block_number]

        for payment in unfinal:
            if payment.transaction_hash is None:
                # No transaction to look up: final while its block is canonical, gone once it is not.
                if is_at_canonical_block(payment):
                    confirm_in_place(payment)
                else:
                    rows_off_chain.append(payment.payment_id)
                continue
            key = (payment.invoice_id, payment.asset_symbol, payment.transaction_hash)
            rows_by_transaction.setdefault(key, []).append(payment)
        moved_transactions: list[tuple[str, str, str]] = []
        for key, rows in rows_by_transaction.items():
            if all(is_at_canonical_block(row) for row in rows):
                for row in rows:
                    confirm_in_place(row)
            elif not rows[0].asset_is_listed:
                # Its token is unknown, so its receipt cannot be read: the rows stay not final until the coin is back.
                logger.warning(
                    "A payment moved to another block, but its coin is no longer in chains.toml; it stays not final",
                    chain_key=self.chain.key,
                    invoice_id=rows[0].invoice_id,
                    asset_symbol=rows[0].asset_symbol,
                    transaction_hash=rows[0].transaction_hash,
                )
            else:
                moved_transactions.append(key)
        canonical_transactions = await self.read_moved_transactions(
            {key: rows_by_transaction[key] for key in moved_transactions},
            endpoint=endpoint,
            finalized_number=finalized_number,
        )
        return *await self.keep_confirmed(
            endpoint, unfinal=unfinal, confirmed=confirmed, canonical_transactions=canonical_transactions
        ), rows_off_chain

    async def keep_confirmed(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        unfinal: list[UnfinalPayment],
        confirmed: dict[int, BlockHead],
        canonical_transactions: list[CanonicalTransactionPayments],
    ) -> tuple[dict[int, BlockHead], list[CanonicalTransactionPayments]]:
        """What a second provider shows too. The rest stays not final, so it is never counted or refunded, and one
        invented payment cannot stop the chain's other ones."""
        # A row without a transaction names no sender, and one whose coin left chains.toml no token: nothing to compare.
        transfer_by_payment_id = {
            row.payment_id: build_chain_transfer(row, deposit=row)
            for row in unfinal
            if row.payment_id in confirmed and row.transaction_hash is not None and row.asset_is_listed
        }
        row_by_transaction = {(row.invoice_id, row.asset_symbol, row.transaction_hash): row for row in unfinal}
        transfers_by_transaction = [
            (
                transaction,
                {
                    build_chain_transfer(
                        payment,
                        deposit=row_by_transaction[
                            transaction.invoice_id, transaction.asset_symbol, transaction.transaction_hash
                        ],
                    )
                    for payment in transaction.payments
                },
            )
            for transaction in canonical_transactions
        ]
        shown_twice = await self.rpc_client.find_confirmed_transfers(
            endpoint,
            transfers=set(transfer_by_payment_id.values()).union(
                *(transfers for _, transfers in transfers_by_transaction)
            ),
        )
        return (
            {
                payment_id: head
                for payment_id, head in confirmed.items()
                if payment_id not in transfer_by_payment_id or transfer_by_payment_id[payment_id] in shown_twice
            },
            [transaction for transaction, transfers in transfers_by_transaction if transfers <= shown_twice],
        )

    async def read_moved_transactions(
        self,
        rows_by_transaction: dict[tuple[str, str, str], list[UnfinalPayment]],
        *,
        endpoint: EVMRPCEndpoint,
        finalized_number: int,
    ) -> list[CanonicalTransactionPayments]:
        """What each transaction that left its block pays on the canonical chain; one mined again but not final yet is
        left for a later tick."""
        if not rows_by_transaction:
            return []
        receipts = await endpoint.read_transaction_receipts(
            [transaction_hash for _, _, transaction_hash in rows_by_transaction]
        )
        settled_receipts: list[tuple[tuple[str, str, str], TransactionReceipt | None]] = [
            (key, receipt)
            for key, receipt in zip(rows_by_transaction, receipts, strict=True)
            # Re-mined but not final yet: settled on a later tick.
            if receipt is None or receipt.block_number <= finalized_number
        ]
        # The canonical header's timestamp of each block a moved transaction now sits in (the credit's time).
        moved_block_numbers = sorted(
            {receipt.block_number for _, receipt in settled_receipts if receipt is not None and receipt.succeeded}
        )
        moved_timestamps = {
            head.number: head.timestamp for head in await endpoint.read_block_heads_by_number(moved_block_numbers)
        }
        senders_with_code = await endpoint.read_addresses_with_code(
            sorted(
                {
                    sender
                    for key, receipt in settled_receipts
                    for sender in list_canonical_senders(rows_by_transaction[key], receipt=receipt)
                }
            )
        )
        return [
            CanonicalTransactionPayments(
                invoice_id=invoice_id,
                asset_symbol=asset_symbol,
                transaction_hash=transaction_hash,
                payments=find_canonical_payments(
                    rows_by_transaction[invoice_id, asset_symbol, transaction_hash],
                    receipt=receipt,
                    block_timestamp_by_number=moved_timestamps,
                    senders_with_code=senders_with_code,
                ),
            )
            for (invoice_id, asset_symbol, transaction_hash), receipt in settled_receipts
        ]
