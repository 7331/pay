"""Looks for new money on static deposit addresses, which are watched forever. Addresses made or paid within a day get a
pass every minute and the rest every 20 minutes, in slices, so more addresses make a pass longer and never a tick. The
balance decides how much came in and logs only say who sent it, so when they cannot be read the money is recorded with
no sender."""

from datetime import UTC, datetime, timedelta
from itertools import batched
import math

import httpx
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.evm_rpc_api.client import build_token_transfer
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import BlockHeads, LogEntry
from app.infrastructure.evm_rpc_api.multicall3_codec import MULTICALL3_CHUNK_SIZE
from app.infrastructure.postgres.client import SessionFactory
from app.payments.chain_watcher.enums import StaticDepositScanTier
from app.payments.chain_watcher.transfer_logs import (
    ADDRESSES_PER_LOG_FILTER,
    MINIMUM_LOG_RANGE_BLOCKS,
    build_transfer_topics,
    list_static_deposit_transfers,
)
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.holder_balance_reader import HolderBalanceReader
from app.payments.chains.models import EVMChainConfiguration
from app.payments.chains.service import select_sweepable_balances
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.models import ReconciliationFinding
from app.payments.static_deposit_addresses.models import (
    ScannedStaticDeposit,
    StaticDepositReading,
    StaticDepositRise,
    StaticDepositTransfer,
)
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService

logger = structlog.get_logger(__name__)

# Two aggregate3 eth_calls of 500 a tick, both tiers together: 100 addresses with Polygon's 10 coins.
STATIC_DEPOSIT_MAXIMUM_BALANCE_CALLS_PER_TICK = 2 * MULTICALL3_CHUNK_SIZE
# While a cold pass runs or is due, the hot tier reads at most this share of the budget: thousands of hot addresses
# must not stall the cold tier's pass for hours.
STATIC_DEPOSIT_HOT_TIER_SHARE_OF_BUDGET = 0.75
# How far back the Transfer logs of new money are read at most: two cold scan intervals, since a cold address's money
# can be that old when its pass finds it, and never less than the floor, which covers a hot pass. Older money is
# recorded with no sender.
STATIC_DEPOSIT_ATTRIBUTION_COLD_INTERVALS = 2
STATIC_DEPOSIT_ATTRIBUTION_MINIMUM_SECONDS = 900
# The widest single eth_getLogs; MINIMUM_LOG_RANGE_BLOCKS once one is too large for an endpoint.
STATIC_DEPOSIT_ATTRIBUTION_MAXIMUM_BLOCKS = 2_000
# The most eth_getLogs one slice's attribution makes; past it the slice's new money is recorded with no sender.
STATIC_DEPOSIT_MAXIMUM_LOG_CALLS_PER_SLICE = 50


class StaticDepositScanPass(BaseModel):
    """One pass of a static deposit scan tier over its addresses in (created_at, id) order, held
    in memory: a restarted watcher starts a fresh one."""

    scan_tier: StaticDepositScanTier
    # What splits the tiers, fixed when the pass starts.
    hot_since: datetime
    # Unix seconds.
    started_at_timestamp: float
    addresses_per_tick: int
    # The last address read; None before the first slice.
    last_scanned: ScannedStaticDeposit | None = None
    addresses_read: int = 0
    addresses_with_new_money: int = 0
    ticks_taken: int = 0


class StaticDepositScanService:
    def __init__(
        self, *, chain: EVMChainConfiguration, session_factory: SessionFactory, redis: Redis, wiring: InvoiceWiring
    ) -> None:
        self.chain = chain
        self.session_factory = session_factory
        self.redis = redis
        self.wiring = wiring
        self.running_pass_by_tier: dict[StaticDepositScanTier, StaticDepositScanPass] = {}
        # Unix seconds.
        self.last_pass_started_at_timestamp_by_tier: dict[StaticDepositScanTier, float] = {}
        # (address id, coin) pairs now in a logged state, so each is logged when it enters it, not every pass.
        self.gross_below_recorded_keys: set[tuple[str, str]] = set()
        self.credit_deferred_keys: set[tuple[str, str]] = set()
        # How long a tier's last pass took when that was over its interval; cleared by one in time.
        self.slow_pass_seconds_by_tier: dict[StaticDepositScanTier, float] = {}
        self.holder_balance_reader = HolderBalanceReader()

    def readings_on(self, session: AsyncSession) -> StaticDepositReadingsService:
        return StaticDepositReadingsService(session, redis=self.redis, wiring=self.wiring)

    def interval_seconds_of(self, scan_tier: StaticDepositScanTier) -> float:
        if scan_tier is StaticDepositScanTier.HOT:
            return self.chain.static_deposit_hot_scan_interval_seconds
        return self.chain.static_deposit_cold_scan_interval_seconds

    def is_pass_due(self, scan_tier: StaticDepositScanTier, *, now: float) -> bool:
        last_started = self.last_pass_started_at_timestamp_by_tier.get(scan_tier)
        return last_started is None or not 0 <= now - last_started < self.interval_seconds_of(scan_tier)

    async def scan_when_due(self, endpoint: EVMRPCEndpoint, *, block_heads: BlockHeads) -> None:
        """One slice of each tier's running pass within the tick's balance call budget: the hot tier first, held to
        its share while the cold tier has a pass to run, then the cold tier with the rest."""
        budget_addresses = max(1, STATIC_DEPOSIT_MAXIMUM_BALANCE_CALLS_PER_TICK // len(self.chain.assets))
        hot_tier_addresses = (
            max(1, math.floor(budget_addresses * STATIC_DEPOSIT_HOT_TIER_SHARE_OF_BUDGET))
            if StaticDepositScanTier.COLD in self.running_pass_by_tier
            or self.is_pass_due(StaticDepositScanTier.COLD, now=datetime.now(UTC).timestamp())
            else budget_addresses
        )
        hot_addresses_read = await self.scan_tier_slice(
            endpoint,
            block_heads=block_heads,
            scan_tier=StaticDepositScanTier.HOT,
            maximum_addresses=hot_tier_addresses,
        )
        if (cold_tier_addresses := budget_addresses - hot_addresses_read) > 0:
            await self.scan_tier_slice(
                endpoint,
                block_heads=block_heads,
                scan_tier=StaticDepositScanTier.COLD,
                maximum_addresses=cold_tier_addresses,
            )

    def find_slow_pass_findings(self) -> list[ReconciliationFinding]:
        """A ``static_deposit_scan_slow`` alert per tier whose last pass ran over its interval."""
        return [
            ReconciliationFinding(
                problem_key=f"static_deposit_scan_slow:{self.chain.key}:{scan_tier.value}",
                alert_kind="static_deposit_scan_slow",
                message=f"The {scan_tier.value} static deposit address scan on "
                f"{self.chain.name} took {pass_seconds:.0f} s for a {self.interval_seconds_of(scan_tier):.0f} s "
                "interval: raise STATIC_DEPOSIT_MAXIMUM_BALANCE_CALLS_PER_TICK or cap "
                "PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT lower (search the watcher log for `static deposit "
                "scan tier`).",
                columns={
                    "scan tier": scan_tier.value,
                    "pass seconds": f"{pass_seconds:.0f}",
                    "interval seconds": f"{self.interval_seconds_of(scan_tier):.0f}",
                },
            )
            for scan_tier, pass_seconds in sorted(self.slow_pass_seconds_by_tier.items())
        ]

    async def scan_tier_slice(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        block_heads: BlockHeads,
        scan_tier: StaticDepositScanTier,
        maximum_addresses: int,
    ) -> int:
        """One slice of the tier's pass when one is due or running; how many addresses it read."""
        now = datetime.now(UTC).timestamp()
        if (scan_pass := await self.find_or_start_pass(scan_tier, now=now)) is None:
            return 0
        limit = min(scan_pass.addresses_per_tick, maximum_addresses)
        async with self.session_factory() as session:
            page = await self.readings_on(session).list_scan_page(
                self.chain.key,
                hot=scan_tier is StaticDepositScanTier.HOT,
                hot_since=scan_pass.hot_since,
                after=scan_pass.last_scanned,
                limit=limit,
            )
        if page:
            scan_pass.addresses_with_new_money += await self.scan_slice(endpoint, page=page, block_heads=block_heads)
            scan_pass.last_scanned = page[-1]
            scan_pass.addresses_read += len(page)
        scan_pass.ticks_taken += 1
        if len(page) < limit:
            self.end_pass(scan_pass, now=now)
        return len(page)

    async def find_or_start_pass(self, scan_tier: StaticDepositScanTier, *, now: float) -> StaticDepositScanPass | None:
        if (running_pass := self.running_pass_by_tier.get(scan_tier)) is not None:
            return running_pass
        if not self.is_pass_due(scan_tier, now=now):
            return None
        hot_since = datetime.now(UTC) - timedelta(seconds=self.chain.static_deposit_hot_window_seconds)
        async with self.session_factory() as session:
            address_count = await self.readings_on(session).count_chain_static_deposit_addresses(
                self.chain.key, hot=scan_tier is StaticDepositScanTier.HOT, hot_since=hot_since
            )
        started_pass = StaticDepositScanPass(
            scan_tier=scan_tier,
            hot_since=hot_since,
            started_at_timestamp=now,
            addresses_per_tick=self.holder_balance_reader.count_holders_per_tick(
                self.chain, holder_count=address_count, interval_seconds=self.interval_seconds_of(scan_tier)
            ),
        )
        self.running_pass_by_tier[scan_tier] = started_pass
        self.last_pass_started_at_timestamp_by_tier[scan_tier] = now
        return started_pass

    def end_pass(self, scan_pass: StaticDepositScanPass, *, now: float) -> None:
        scan_tier = scan_pass.scan_tier
        del self.running_pass_by_tier[scan_tier]
        if scan_pass.addresses_read == 0:
            return
        interval_seconds = self.interval_seconds_of(scan_tier)
        pass_seconds = now - scan_pass.started_at_timestamp
        logger.info(
            "Every static deposit address of a scan tier scanned in every asset",
            scan_tier=scan_tier.value,
            address_count=scan_pass.addresses_read,
            addresses_with_new_money=scan_pass.addresses_with_new_money,
            tick_count=scan_pass.ticks_taken,
            pass_seconds=round(pass_seconds, 1),
        )
        if pass_seconds <= interval_seconds:
            self.slow_pass_seconds_by_tier.pop(scan_tier, None)
            return
        self.slow_pass_seconds_by_tier[scan_tier] = pass_seconds
        logger.warning(
            "A static deposit scan tier's pass took longer than its interval; raise STATIC_DEPOSIT_MAXIMUM_BALANCE_CALLS_PER_TICK or cap PAY_MAXIMUM_STATIC_DEPOSIT_ADDRESSES_PER_ACCOUNT lower",
            scan_tier=scan_tier.value,
            pass_seconds=round(pass_seconds, 1),
            interval_seconds=interval_seconds,
        )

    async def scan_slice(
        self, endpoint: EVMRPCEndpoint, *, page: list[ScannedStaticDeposit], block_heads: BlockHeads
    ) -> int:
        """Read, attribute and apply one slice; how many of its addresses had new money."""
        readings = await self.read_balances(endpoint, page=page, block_heads=block_heads)
        slice_address_ids = {scanned.static_deposit_address_id for scanned in page}
        async with self.session_factory() as session:
            rises, gross_below_recorded_keys = await self.readings_on(session).find_rises(
                self.chain.key, readings=readings, finalized_block_number=block_heads.finalized.number
            )
        self.log_entered_states(
            slice_address_ids,
            current_keys=gross_below_recorded_keys,
            logged_keys=self.gross_below_recorded_keys,
            message="A static deposit address holds less than its payments explain; nothing recorded",
        )
        if not rises:
            # Nothing to record; money still held is asked to be swept again (a frozen key's sweep ended, say).
            if any(
                select_sweepable_balances(reading.balances_by_symbol, assets=self.chain.assets) for reading in readings
            ):
                await self.apply_slice_readings(readings=readings, transfers=[], block_heads=block_heads)
            return 0
        transfers = await self.read_transfers(
            endpoint, rises=rises, finalized_block_number=block_heads.finalized.number
        )
        credit_deferred_keys = await self.apply_slice_readings(
            readings=readings, transfers=transfers, block_heads=block_heads
        )
        self.log_entered_states(
            slice_address_ids,
            current_keys=credit_deferred_keys,
            logged_keys=self.credit_deferred_keys,
            message="Static deposit address left for the next pass: no price for a coin it received",
        )
        return len({rise.static_deposit_address_id for rise in rises})

    def log_entered_states(
        self,
        slice_address_ids: set[str],
        *,
        current_keys: frozenset[tuple[str, str]],
        logged_keys: set[tuple[str, str]],
        message: str,
    ) -> None:
        """Logs each (address id, coin) pair of the slice that entered the state since the last pass, and forgets
        the slice's pairs that left it."""
        for static_deposit_address_id, asset_symbol in sorted(current_keys - logged_keys):
            logger.warning(message, static_deposit_address_id=static_deposit_address_id, asset_symbol=asset_symbol)
        logged_keys.difference_update({key for key in logged_keys if key[0] in slice_address_ids})
        logged_keys.update(current_keys)

    async def apply_slice_readings(
        self, *, readings: list[StaticDepositReading], transfers: list[StaticDepositTransfer], block_heads: BlockHeads
    ) -> frozenset[tuple[str, str]]:
        async with self.session_factory() as session, session.begin():
            return await self.readings_on(session).apply_readings(
                self.chain.key,
                readings=readings,
                transfers=transfers,
                finalized_block_number=block_heads.finalized.number,
            )

    async def read_balances(
        self, endpoint: EVMRPCEndpoint, *, page: list[ScannedStaticDeposit], block_heads: BlockHeads
    ) -> list[StaticDepositReading]:
        balances_by_symbol_per_address = await self.holder_balance_reader.read_confirmed_holder_balances(
            endpoint,
            rpc_client=self.wiring.rpc_clients[self.chain.key],
            holder_addresses=[scanned.deposit_address for scanned in page],
            assets=self.chain.assets,
            block_hash=block_heads.finalized.hash,
        )
        return [
            StaticDepositReading(
                static_deposit_address_id=scanned.static_deposit_address_id,
                # A failed call is left out: that coin waits for the next pass.
                balances_by_symbol={
                    symbol: balance for symbol, balance in balances_by_symbol.items() if balance is not None
                },
            )
            for scanned, balances_by_symbol in zip(page, balances_by_symbol_per_address, strict=True)
        ]

    async def read_transfers(
        self, endpoint: EVMRPCEndpoint, *, rises: list[StaticDepositRise], finalized_block_number: int
    ) -> list[StaticDepositTransfer]:
        """The Transfer logs into the addresses with new token money; empty when they cannot be read."""
        if not (token_rises := [rise for rise in rises if rise.token_address is not None]):
            return []
        maximum_blocks = ChainFactsService().count_blocks_in_seconds(
            self.chain,
            seconds=max(
                STATIC_DEPOSIT_ATTRIBUTION_COLD_INTERVALS * self.chain.static_deposit_cold_scan_interval_seconds,
                STATIC_DEPOSIT_ATTRIBUTION_MINIMUM_SECONDS,
            ),
        )
        earliest_block = max(finalized_block_number - maximum_blocks + 1, 0)
        from_block = max(
            min(
                rise.last_scanned_block_number + 1 if rise.last_scanned_block_number is not None else earliest_block
                for rise in token_rises
            ),
            earliest_block,
        )
        token_addresses = sorted({rise.token_address for rise in token_rises if rise.token_address is not None})
        deposit_addresses = sorted({rise.deposit_address.lower() for rise in token_rises})
        try:
            read_result = await self.read_transfer_logs(
                endpoint,
                token_addresses=token_addresses,
                deposit_addresses=deposit_addresses,
                from_block=from_block,
                to_block=finalized_block_number,
            )
            match read_result:
                case list() as log_entries:
                    await self.wiring.rpc_clients[self.chain.key].confirm_transfers(
                        endpoint, transfers={build_token_transfer(entry) for entry in log_entries}
                    )
                case str():
                    pass
        except httpx.HTTPError as error:
            read_result = type(error).__name__
        match read_result:
            case str() as skip_reason:
                logger.warning(
                    "Transfer logs into static deposit addresses unreadable; their money is recorded with no sender",
                    from_block_number=from_block,
                    to_block_number=finalized_block_number,
                    error_type=skip_reason,
                )
                return []
            case list() as log_entries:
                return list_static_deposit_transfers(log_entries)

    async def read_transfer_logs(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        token_addresses: list[str],
        deposit_addresses: list[str],
        from_block: int,
        to_block: int,
    ) -> list[LogEntry] | str:
        """Each filter of addresses over the window in ranges of ``STATIC_DEPOSIT_ATTRIBUTION_MAXIMUM_BLOCKS``, or of
        ``MINIMUM_LOG_RANGE_BLOCKS`` for the rest of the read once one is too large for the endpoint; returns a skip
        reason when a narrow range is still too large or the window takes more than
        ``STATIC_DEPOSIT_MAXIMUM_LOG_CALLS_PER_SLICE`` calls."""
        log_entries: list[LogEntry] = []
        range_blocks = STATIC_DEPOSIT_ATTRIBUTION_MAXIMUM_BLOCKS
        calls_made = 0
        for deposit_chunk in batched(deposit_addresses, ADDRESSES_PER_LOG_FILTER, strict=False):
            range_from_block = from_block
            while range_from_block <= to_block:
                if calls_made >= STATIC_DEPOSIT_MAXIMUM_LOG_CALLS_PER_SLICE:
                    return "log_calls_spent"
                calls_made += 1
                range_to_block = min(range_from_block + range_blocks - 1, to_block)
                range_entries = await endpoint.read_logs(
                    addresses=token_addresses,
                    topics=build_transfer_topics(deposit_chunk),
                    from_block=range_from_block,
                    to_block=range_to_block,
                )
                if range_entries is None:
                    if range_blocks <= MINIMUM_LOG_RANGE_BLOCKS:
                        return "range_too_large"
                    range_blocks = MINIMUM_LOG_RANGE_BLOCKS
                    continue
                log_entries.extend(range_entries)
                range_from_block = range_to_block + 1
        return log_entries
