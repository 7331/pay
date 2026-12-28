"""Finds what needs the operator on one chain: stuck payouts, failed sweeps, stale prices, money left behind. It only
reads: it never changes a row or sends a transaction. ``reconcile`` runs every check, the watcher only the cheap
ones."""

from datetime import UTC, datetime, timedelta

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.evm_rpc_api.endpoint import ZERO_ADDRESS
from app.infrastructure.postgres.models import WALArchiverStatus
from app.infrastructure.postgres.wal_archiver import WALArchiverStatusReader
from app.payments.account_events.service import AccountEventService
from app.payments.chain_watcher.deposit_balance_reconciliation import DepositBalanceReconciliationService
from app.payments.chain_watcher.heartbeat_service import (
    WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS,
    WatcherHeartbeatService,
)
from app.payments.chain_watcher.models import ReconciliationCheckResult
from app.payments.chain_watcher.repository import ChainWatcherRepository
from app.payments.chain_watcher.tables import CursorStream
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.holder_balance_reader import HolderBalanceReader
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration
from app.payments.invoices.enums import InvoiceEventType, InvoiceStatus
from app.payments.invoices.models import InvoiceSettlementState
from app.payments.invoices.reconciliation_service import InvoiceReconciliationService
from app.payments.invoices.wiring import InvoiceWiring
from app.payments.settlements.enums import OperationFailureReason, OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue, ReconciliationFinding, RefundNeedingOwner
from app.payments.settlements.service import SettlementService
from app.payments.static_deposit_addresses.readings_service import StaticDepositReadingsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter

# Past it the watcher is not keeping up (catching up after a stall, or failing): 5 minutes of Polygon blocks (150), or
# twice the chain's expected finality where that is longer, since `finalized` moves in jumps (Arbitrum's, of minutes of
# blocks, can land between a tick's read and this check).
WATCHER_BEHIND_MAXIMUM_SECONDS = 300
# A sweep or refund normally goes final within a few minutes after its block is finalized; fee bumps and the 5-minute
# unproven-end wait included.
STUCK_OPERATION_AGE = timedelta(minutes=30)
DEFERRED_REFUND_MAXIMUM_AGE = timedelta(minutes=30)
# Public endpoints trail the head by a few seconds and the feeds update on their heartbeat or a deviation.
PRICE_FEED_STALE_GRACE_SECONDS = 60
WAL_ARCHIVING_FAILING_AFTER = timedelta(minutes=5)
# Fifteen archive_timeout periods: about 15 segments (240 MB) waiting.
WAL_ARCHIVING_STALLED_AFTER = timedelta(minutes=15)
BYTES_PER_MEGABYTE = 1024 * 1024
# The event each resolved operation records on its invoice (``ChainReadingsService.apply_settlement_outcome``).
OUTCOME_EVENT_TYPES: dict[tuple[OperationKind, OperationStatus], InvoiceEventType] = {
    (OperationKind.SWEEP, OperationStatus.FAILED): InvoiceEventType.SWEEP_FAILED,
    (OperationKind.REFUND, OperationStatus.FINAL): InvoiceEventType.REFUNDED,
    (OperationKind.REFUND, OperationStatus.NEEDS_OWNER): InvoiceEventType.REFUND_NEEDS_OWNER,
    (OperationKind.REFUND, OperationStatus.WAITING_FOR_FLOAT): InvoiceEventType.REFUND_WAITING_FOR_FLOAT,
}


class ReconciliationService:
    def __init__(self, session: AsyncSession, *, redis: Redis, wiring: InvoiceWiring) -> None:
        self.session = session
        self.wiring = wiring
        self.heartbeat_service = WatcherHeartbeatService(redis)
        self.cursor_repository = ChainWatcherRepository(session=session)
        self.invoice_reconciliation_service = InvoiceReconciliationService(session)
        self.settlement_service = SettlementService(session, operator_key_addresses=wiring.operator_key_addresses)
        self.account_event_service = AccountEventService(
            session, public_base_url=wiring.public_base_url, chains_service=wiring.chains_service
        )
        self.static_deposit_readings_service = StaticDepositReadingsService(session, redis=redis, wiring=wiring)
        self.deposit_balance_reconciliation_service = DepositBalanceReconciliationService(
            session, redis=redis, wiring=wiring
        )
        self.holder_balance_reader = HolderBalanceReader()

    async def run_every_check(self, chain: ChainConfiguration) -> list[ReconciliationCheckResult]:
        """``reconcile``: every check, the deposit balance read over every deposit included. A Monero chain has the
        price feeds and the database here; ``monero_scanner_health.py`` checks its scanner."""
        match chain:
            case EVMChainConfiguration():
                return await self.run_every_evm_check(chain)
            case _:
                return [await self.check_price_feeds(chain), await self.check_wal_archiving()]

    async def list_refunds_needing_owner(self, chain: EVMChainConfiguration) -> list[RefundNeedingOwner]:
        return [
            refund
            for refund in await self.settlement_service.list_refunds_needing_owner()
            if refund.chain_key == chain.key
        ]

    async def run_every_evm_check(self, chain: EVMChainConfiguration) -> list[ReconciliationCheckResult]:
        refunds_needing_owner = await self.list_refunds_needing_owner(chain)
        return [
            await self.check_watcher_progress(chain, include_heartbeat=True),
            await self.check_price_feeds(chain),
            await self.check_outgoing_operations(chain, refunds_needing_owner=refunds_needing_owner),
            await self.check_operator_float(chain, refunds_needing_owner=refunds_needing_owner),
            await self.check_unapplied_outcomes(chain),
            await self.check_settlement_consistency(chain),
            await self.check_sender_less_stray_payments(chain),
            await self.check_deferred_automatic_refunds(chain),
            await self.check_wal_archiving(),
            await self.deposit_balance_reconciliation_service.check_deposit_balances(
                chain, chain_unreadable_finding=self.chain_unreadable_finding(chain, check_name="deposit_balances")
            ),
            await self.deposit_balance_reconciliation_service.check_static_deposit_balances(
                chain,
                chain_unreadable_finding=self.chain_unreadable_finding(chain, check_name="static_deposit_balances"),
            ),
        ]

    async def run_alert_checks(self, chain: EVMChainConfiguration) -> list[ReconciliationCheckResult]:
        """The watcher's: a few reads each, nothing that grows with the deposit count. Its own heartbeat is left out
        (a watcher that runs this just ticked; the container healthcheck covers one that stopped)."""
        refunds_needing_owner = await self.list_refunds_needing_owner(chain)
        return [
            await self.check_watcher_progress(chain, include_heartbeat=False),
            await self.check_price_feeds(chain),
            await self.check_outgoing_operations(chain, refunds_needing_owner=refunds_needing_owner),
            await self.check_operator_float(chain, refunds_needing_owner=refunds_needing_owner),
            await self.check_wal_archiving(),
        ]

    def describe_amount(self, base_units: int, *, chain: EVMChainConfiguration, symbol: str) -> str:
        if (asset := ChainFactsService().find_asset(chain, symbol=symbol)) is None:
            return f"{base_units} base units of {symbol}"
        return f"{DecimalAmountFormatter().format_base_units(base_units, decimals=asset.decimals)} {symbol}"

    # Watcher progress

    async def check_watcher_progress(
        self, chain: EVMChainConfiguration, *, include_heartbeat: bool
    ) -> ReconciliationCheckResult:
        findings: list[ReconciliationFinding] = []
        summary_parts: list[str] = []
        try:
            block_heads = await self.wiring.rpc_clients[chain.key].call_with_failover(
                lambda endpoint: endpoint.read_block_heads()
            )
        except httpx.HTTPError:
            findings.append(self.chain_unreadable_finding(chain, check_name="watcher_progress"))
        else:
            progress_text, behind_findings = await self.compare_applied_with_finalized(
                chain, finalized_block_number=block_heads.finalized.number
            )
            summary_parts.append(progress_text)
            findings.extend(behind_findings)
        if include_heartbeat:
            heartbeat_text, silent_findings = await self.check_heartbeat(chain)
            summary_parts.append(heartbeat_text)
            findings.extend(silent_findings)
        return ReconciliationCheckResult(
            check_name="watcher_progress", summary="; ".join(summary_parts) or "chain unreadable", findings=findings
        )

    async def compare_applied_with_finalized(
        self, chain: EVMChainConfiguration, *, finalized_block_number: int
    ) -> tuple[str, list[ReconciliationFinding]]:
        cursors = await self.cursor_repository.read_cursors(chain.key)
        if (applied_block_number := cursors.get(CursorStream.FINALIZED_HEAD)) is None:
            return f"finalized head {finalized_block_number}, no reading applied yet", []
        blocks_behind = finalized_block_number - applied_block_number
        progress_text = (
            f"finalized head {finalized_block_number}, applied {applied_block_number} ({blocks_behind} behind)"
        )
        maximum_seconds_behind = max(WATCHER_BEHIND_MAXIMUM_SECONDS, 2 * chain.expected_finality_seconds)
        if blocks_behind * chain.seconds_per_block <= maximum_seconds_behind:
            return progress_text, []
        return progress_text, [
            ReconciliationFinding(
                problem_key=f"watcher_behind:{chain.key}",
                alert_kind="watcher_behind",
                message=f"The {chain.name} watcher is {blocks_behind} blocks behind the finalized head.",
                columns={
                    "chain": chain.key,
                    "applied": str(applied_block_number),
                    "finalized": str(finalized_block_number),
                    "behind": str(blocks_behind),
                },
            )
        ]

    async def check_heartbeat(self, chain: EVMChainConfiguration) -> tuple[str, list[ReconciliationFinding]]:
        try:
            seconds_since_tick = await self.heartbeat_service.find_seconds_since_last_tick(chain.key)
        except RedisError:
            seconds_since_tick = None
        if seconds_since_tick is None:
            last_tick_text, heartbeat_text = "none", "no completed tick in the heartbeat"
        else:
            last_tick_text = f"{self.describe_seconds(seconds_since_tick)} ago"
            heartbeat_text = f"last completed tick {last_tick_text}"
            if seconds_since_tick <= WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS:
                return heartbeat_text, []
        return heartbeat_text, [
            ReconciliationFinding(
                problem_key=f"watcher_heartbeat:{chain.key}",
                message=f"The {chain.name} watcher has not completed a tick for over "
                f"{WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS} s.",
                columns={"chain": chain.key, "last tick": last_tick_text},
            )
        ]

    def chain_unreadable_finding(self, chain: EVMChainConfiguration, *, check_name: str) -> ReconciliationFinding:
        return ReconciliationFinding(
            problem_key=f"chain_unreadable:{chain.key}:{check_name}",
            message=f"No {chain.name} RPC endpoint answered; this check read nothing.",
            columns={"chain": chain.key, "check": check_name, "state": "no endpoint answered"},
        )

    # Price feeds

    async def check_price_feeds(self, chain: ChainConfiguration) -> ReconciliationCheckResult:
        """Each Chainlink feed's age against its own heartbeat plus a grace minute; a feed that reverts or answers
        nonsense; a rollup's sequencer reported down or just back."""
        labels_by_feed: dict[str, list[str]] = {}
        # Each feed's own heartbeat and quote limit (XMR/USD is a 24 h feed); a feed two assets share keeps the larger.
        heartbeat_seconds_by_feed: dict[str, int] = {}
        maximum_price_age_seconds_by_feed: dict[str, int] = {}
        feed_limits = [
            (asset.usd_feed, f"{asset.symbol}/USD", asset.price_feed_heartbeat_seconds, asset.maximum_price_age_seconds)
            for asset in chain.assets
        ] + [(chain.eur_usd_feed, "EUR/USD", chain.price_feed_heartbeat_seconds, chain.maximum_price_age_seconds)]
        for feed_address, pair_label, heartbeat_seconds, maximum_price_age_seconds in feed_limits:
            labels_by_feed.setdefault(feed_address, []).append(pair_label)
            heartbeat_seconds_by_feed[feed_address] = max(
                heartbeat_seconds, heartbeat_seconds_by_feed.get(feed_address, 0)
            )
            # Two assets on one feed: quotes end at each asset's own limit, so the report uses the stricter one.
            maximum_price_age_seconds_by_feed[feed_address] = min(
                maximum_price_age_seconds,
                maximum_price_age_seconds_by_feed.get(feed_address, maximum_price_age_seconds),
            )
        feed_addresses = list(labels_by_feed)
        try:
            readings = await self.wiring.chainlink_clients[chain.key].read_feeds(
                [(feed_address, None) for feed_address in feed_addresses],
                sequencer_uptime_feed=chain.sequencer_uptime_feed,
            )
        except httpx.HTTPError as error:
            return ReconciliationCheckResult(
                check_name="price_feeds",
                summary=f"{len(feed_addresses)} feeds, not readable",
                findings=[
                    ReconciliationFinding(
                        problem_key=f"price_feed_unreadable:{chain.key}",
                        alert_kind="price_feed_unreadable",
                        message=f"The {chain.name} prices cannot be used: {error}. No price, no quote and no "
                        "automatic refund until this is over.",
                        columns={"chain": chain.key, "error": str(error)},
                    )
                ],
            )
        now_timestamp = datetime.now(UTC).timestamp()
        findings: list[ReconciliationFinding] = []
        ages = [max(0.0, now_timestamp - reading.updated_at_timestamp) for reading in readings]
        for reading, age_seconds in zip(readings, ages, strict=True):
            heartbeat_seconds = heartbeat_seconds_by_feed[reading.feed_address]
            if age_seconds <= heartbeat_seconds + PRICE_FEED_STALE_GRACE_SECONDS:
                continue
            pair_names = ", ".join(labels_by_feed[reading.feed_address])
            findings.append(
                ReconciliationFinding(
                    problem_key=f"price_feed_stale:{chain.key}:{reading.feed_address}",
                    alert_kind="price_feed_stale",
                    message=f"The {pair_names} price feed on {chain.name} last updated "
                    f"{self.describe_seconds(age_seconds)} ago (heartbeat {heartbeat_seconds} s); no "
                    f"quote uses it past {self.describe_seconds(maximum_price_age_seconds_by_feed[reading.feed_address])}.",
                    columns={
                        "feed": pair_names,
                        "address": reading.feed_address,
                        "updated": f"{self.describe_seconds(age_seconds)} ago",
                    },
                )
            )
        return ReconciliationCheckResult(
            check_name="price_feeds",
            summary=f"{len(readings)} feeds, oldest answer {self.describe_seconds(max(ages))} old "
            f"(each stale past its heartbeat plus {PRICE_FEED_STALE_GRACE_SECONDS} s)",
            findings=findings,
        )

    # WAL archiving

    async def check_wal_archiving(self) -> ReconciliationCheckResult:
        if (status := await WALArchiverStatusReader(self.session).read_status()).archive_mode == "off":
            return ReconciliationCheckResult(
                check_name="wal_archiving", summary="archive_mode off: WAL is not archived here", findings=[]
            )
        now = status.database_time
        waiting_text = self.describe_waiting_segments(status)
        summary = (
            f"archive_mode {status.archive_mode}; {status.archived_count} archived, last "
            f"{self.describe_age(status.last_archived_time, now=now)}; {status.failed_count} failed, last "
            f"{self.describe_age(status.last_failed_time, now=now)}; {waiting_text}"
        )
        since_last_archived = now - (status.last_archived_time or status.server_started_time)
        failing = (
            status.last_failed_time is not None
            and (status.last_archived_time is None or status.last_failed_time > status.last_archived_time)
            and since_last_archived > WAL_ARCHIVING_FAILING_AFTER
        )
        stalled = not failing and status.ready_segment_count != 0 and since_last_archived > WAL_ARCHIVING_STALLED_AFTER
        columns = {
            "last archived": self.describe_age(status.last_archived_time, now=now),
            "last failure": self.describe_age(status.last_failed_time, now=now),
            "failed in total": str(status.failed_count),
            "waiting": waiting_text,
        }
        consequence = (
            f"{waiting_text} in pg_wal, which grows until archiving works again (a full disk stops Postgres); the "
            "newest WAL is not off the box. Read the Postgres container's log (wal-g wal-push)."
        )
        findings: list[ReconciliationFinding] = []
        if failing:
            findings.append(
                ReconciliationFinding(
                    problem_key="wal_archiving_failing",
                    alert_kind="wal_archiving_failing",
                    message=f"WAL archiving is failing: last success "
                    f"{self.describe_age(status.last_archived_time, now=now)}, last failure "
                    f"{self.describe_age(status.last_failed_time, now=now)}. {consequence}",
                    columns=columns,
                )
            )
        elif stalled:
            findings.append(
                ReconciliationFinding(
                    problem_key="wal_archiving_stalled",
                    alert_kind="wal_archiving_stalled",
                    message="WAL archiving has stalled with no failure recorded (archive_command hanging?): last "
                    f"success {self.describe_age(status.last_archived_time, now=now)}. {consequence}",
                    columns=columns,
                )
            )
        return ReconciliationCheckResult(check_name="wal_archiving", summary=summary, findings=findings)

    def describe_waiting_segments(self, status: WALArchiverStatus) -> str:
        if status.ready_segment_count is None:
            return "waiting segments not listable by this role"
        megabytes = status.ready_segment_count * status.wal_segment_size_bytes // BYTES_PER_MEGABYTE
        return f"{status.ready_segment_count} segments ({megabytes} MB) waiting"

    def describe_seconds(self, seconds: float) -> str:
        if seconds < 120:
            return f"{int(seconds)} s"
        if seconds < 7_200:
            return f"{int(seconds // 60)} min"
        return f"{seconds / 3_600:.1f} h"

    def describe_age(self, moment: datetime | None, *, now: datetime) -> str:
        return "never" if moment is None else f"{self.describe_seconds((now - moment).total_seconds())} ago"

    # Outgoing operations

    async def check_outgoing_operations(
        self, chain: EVMChainConfiguration, *, refunds_needing_owner: list[RefundNeedingOwner]
    ) -> ReconciliationCheckResult:
        now = datetime.now(UTC)
        # A mined operation waits for its block to be finalized, so the chain's finality is added to the normal age.
        stuck_after = STUCK_OPERATION_AGE + timedelta(seconds=chain.expected_finality_seconds)
        stuck_operations = await self.settlement_service.list_unresolved_operations_created_before(
            chain.key, created_before=now - stuck_after
        )
        sweep_blocked_invoices = await self.invoice_reconciliation_service.list_sweep_blocked_invoices(chain.key)
        stuck_static_deposit_sweeps = (
            await self.settlement_service.list_unresolved_static_deposit_sweeps_created_before(
                chain.key, created_before=now - stuck_after
            )
        )
        sweep_blocked_static_deposit_address_ids = (
            await self.static_deposit_readings_service.list_sweep_blocked_static_deposit_address_ids(chain.key)
        )
        findings: list[ReconciliationFinding] = []
        for operation in stuck_operations:
            minutes = int((now - operation.created_at).total_seconds() // 60)
            findings.append(
                ReconciliationFinding(
                    problem_key=f"operation_stuck:{operation.operation_id}",
                    alert_kind="operation_stuck",
                    invoice_id=operation.invoice_id,
                    message=f"{operation.kind.value.capitalize()} {operation.operation_id} of {operation.invoice_id} "
                    f"is still {operation.status.value} after {minutes} minutes.",
                    columns={
                        "operation": str(operation.operation_id),
                        "kind": operation.kind.value,
                        "invoice": operation.invoice_id,
                        "status": operation.status.value,
                        "age": f"{minutes} min",
                    },
                )
            )
        for refund in refunds_needing_owner:
            amount_text = self.describe_amount(refund.amount_base_units, chain=chain, symbol=refund.asset_symbol)
            waiting = refund.status == OperationStatus.WAITING_FOR_FLOAT
            findings.append(
                ReconciliationFinding(
                    problem_key=f"refund_{refund.status.value}:{refund.operation_id}",
                    # A refund waiting for float is alerted per asset by the float check.
                    alert_kind=None if waiting else "refund_needs_owner",
                    invoice_id=refund.invoice_id,
                    message=f"Refund {refund.operation_id} of {refund.invoice_id} ({amount_text}) "
                    + (
                        "waits for float."
                        if waiting
                        else "ended unproven: check the chain, then `refunds mark-paid` or `refunds mark-unpaid`."
                    ),
                    columns={
                        "operation": str(refund.operation_id),
                        "kind": "refund",
                        "invoice": refund.invoice_id,
                        "status": refund.status.value,
                        "amount": amount_text,
                        "recipient": refund.recipient_address,
                    },
                )
            )
        findings.extend(
            ReconciliationFinding(
                problem_key=f"sweep_failed:{invoice.invoice_id}",
                alert_kind="sweep_failed",
                invoice_id=invoice.invoice_id,
                message=f"A sweep of {invoice.invoice_id} failed; its money stays in the deposit until "
                f"`sweep-invoice {invoice.invoice_id}` (a token frozen by its issuer: add `--skip-token <SYMBOL>`).",
                columns={"operation": "", "kind": "sweep", "invoice": invoice.invoice_id, "status": "sweep_blocked"},
            )
            for invoice in sweep_blocked_invoices
        )
        for static_deposit_sweep in stuck_static_deposit_sweeps:
            minutes = int((now - static_deposit_sweep.created_at).total_seconds() // 60)
            findings.append(
                ReconciliationFinding(
                    problem_key=f"operation_stuck:{static_deposit_sweep.operation_id}",
                    alert_kind="operation_stuck",
                    message=f"Static deposit sweep {static_deposit_sweep.operation_id} of "
                    f"{static_deposit_sweep.static_deposit_address_id} is still {static_deposit_sweep.status.value} "
                    f"after {minutes} minutes.",
                    columns={
                        "operation": str(static_deposit_sweep.operation_id),
                        "kind": "static_deposit_sweep",
                        "static address": static_deposit_sweep.static_deposit_address_id,
                        "status": static_deposit_sweep.status.value,
                        "age": f"{minutes} min",
                    },
                )
            )
        findings.extend(
            ReconciliationFinding(
                problem_key=f"static_deposit_sweep_failed:{static_deposit_address_id}",
                alert_kind="sweep_failed",
                message=f"A sweep of static deposit address {static_deposit_address_id} failed; its money stays there "
                f"until `sweep-static-deposit-address {static_deposit_address_id}` (a token frozen by its issuer: add "
                "`--skip-token <SYMBOL>`, which later automatic sweeps keep).",
                columns={
                    "operation": "",
                    "kind": "static_deposit_sweep",
                    "static address": static_deposit_address_id,
                    "status": "sweep_blocked",
                },
            )
            for static_deposit_address_id in sweep_blocked_static_deposit_address_ids
        )
        return ReconciliationCheckResult(
            check_name="outgoing_operations",
            summary=f"{len(stuck_operations) + len(stuck_static_deposit_sweeps)} unresolved past "
            f"{int(stuck_after.total_seconds() // 60)} min, {len(refunds_needing_owner)} refunds for the owner, "
            f"{len(sweep_blocked_invoices) + len(sweep_blocked_static_deposit_address_ids)} sweeps blocked",
            findings=findings,
        )

    # Operator float

    async def check_operator_float(
        self, chain: EVMChainConfiguration, *, refunds_needing_owner: list[RefundNeedingOwner]
    ) -> ReconciliationCheckResult:
        # Refunds are paid by the refund key alone; the sweepers' gas is the operator key check's.
        operator_address = self.settlement_service.get_refund_key_address(chain.key)
        needed_by_symbol: dict[str, int] = {}
        waiting_count_by_symbol: dict[str, int] = {}
        for refund in refunds_needing_owner:
            if refund.status != OperationStatus.WAITING_FOR_FLOAT:
                continue
            needed_by_symbol[refund.asset_symbol] = needed_by_symbol.get(refund.asset_symbol, 0) + (
                refund.amount_base_units
            )
            waiting_count_by_symbol[refund.asset_symbol] = waiting_count_by_symbol.get(refund.asset_symbol, 0) + 1
        if operator_address == ZERO_ADDRESS:
            return ReconciliationCheckResult(
                check_name="operator_float",
                summary="no operator key in this process's settings; float not read",
                findings=[
                    ReconciliationFinding(
                        problem_key=f"float_unknown:{chain.key}:{symbol}",
                        message=f"{count} refunds wait for float in {symbol}.",
                        columns={"asset": symbol, "waiting refunds": str(count)},
                    )
                    for symbol, count in waiting_count_by_symbol.items()
                ],
            )
        native = ChainFactsService().get_native_asset(chain)
        assets = [
            native,
            *(ChainFactsService().find_asset(chain, symbol=symbol) for symbol in sorted(needed_by_symbol)),
        ]
        read_assets = list({asset.symbol: asset for asset in assets if asset is not None}.values())
        try:
            (held_by_symbol,) = await self.wiring.rpc_clients[chain.key].call_with_failover(
                lambda endpoint: self.holder_balance_reader.read_holder_balances(
                    endpoint, holder_addresses=[operator_address], assets=read_assets, block_hash=None
                )
            )
        except httpx.HTTPError:
            return ReconciliationCheckResult(
                check_name="operator_float",
                summary=f"operator {operator_address}: balances not readable",
                findings=[self.chain_unreadable_finding(chain, check_name="operator_float")],
            )
        findings: list[ReconciliationFinding] = []
        for symbol, needed in sorted(needed_by_symbol.items()):
            if (held := held_by_symbol.get(symbol)) is not None and held >= needed:
                continue
            needed_text = self.describe_amount(needed, chain=chain, symbol=symbol)
            held_text = "unreadable" if held is None else self.describe_amount(held, chain=chain, symbol=symbol)
            findings.append(
                ReconciliationFinding(
                    problem_key=f"float_low:{chain.key}:{symbol}",
                    alert_kind="float_low",
                    message=f"{waiting_count_by_symbol[symbol]} refunds on {chain.name} wait for float: they need "
                    f"{needed_text}, the operator holds {held_text}. Top up the operator wallet.",
                    columns={
                        "asset": symbol,
                        "waiting refunds": str(waiting_count_by_symbol[symbol]),
                        "needed": needed_text,
                        "held": held_text,
                    },
                )
            )
        native_text = (
            "unreadable"
            if (native_held := held_by_symbol[native.symbol]) is None
            else self.describe_amount(native_held, chain=chain, symbol=native.symbol)
        )
        return ReconciliationCheckResult(
            check_name="operator_float",
            summary=f"operator {operator_address} holds {native_text}; "
            f"{sum(waiting_count_by_symbol.values())} refunds waiting for float",
            findings=findings,
        )

    # Outcomes committed on an operation but never applied to its invoice

    async def check_unapplied_outcomes(self, chain: EVMChainConfiguration) -> ReconciliationCheckResult:
        operation_counts = [
            count
            for count in await self.settlement_service.count_operations_by_invoice(
                chain.key, statuses=sorted({status for _, status in OUTCOME_EVENT_TYPES})
            )
            if (count.kind, count.status) in OUTCOME_EVENT_TYPES
        ]
        compared_invoice_ids = sorted({count.invoice_id for count in operation_counts})
        # An invoice with no event at all has no event history to compare (production's first invoices, 2026-10-09,
        # predate the kept events); a lost outcome shows on an invoice whose other events are there.
        invoice_ids_with_events = await self.account_event_service.list_invoice_ids_with_events(compared_invoice_ids)
        event_counts = await self.account_event_service.count_invoice_events(
            compared_invoice_ids,
            event_types=[event_type.value for event_type in OUTCOME_EVENT_TYPES.values()],
        )
        findings: list[ReconciliationFinding] = []
        for count in sorted(operation_counts, key=lambda count: (count.invoice_id, count.kind, count.status)):
            event_type = OUTCOME_EVENT_TYPES[count.kind, count.status].value
            recorded = event_counts.get((count.invoice_id, event_type), 0)
            if recorded >= count.count or count.invoice_id not in invoice_ids_with_events:
                continue
            several_failed_sweeps = count.kind == OperationKind.SWEEP and count.count > 1
            findings.append(
                ReconciliationFinding(
                    problem_key=f"outcome_unapplied:{count.invoice_id}:{event_type}",
                    invoice_id=count.invoice_id,
                    message=f"{count.invoice_id} has {count.count} {count.kind.value} {count.status.value} but "
                    f"{recorded} `{event_type}` events: the outcome looks unapplied to the invoice."
                    + (
                        " Several failed sweeps on one invoice also hint at a lost block."
                        if several_failed_sweeps
                        else ""
                    ),
                    columns={
                        "invoice": count.invoice_id,
                        "operations": f"{count.count} {count.kind.value} {count.status.value}",
                        "events": f"{recorded} {event_type}",
                    },
                )
            )
        return ReconciliationCheckResult(
            check_name="unapplied_outcomes",
            summary=f"{sum(count.count for count in operation_counts)} resolved operations on "
            f"{len(compared_invoice_ids)} invoices; {len(compared_invoice_ids) - len(invoice_ids_with_events)} "
            "with no event history skipped",
            findings=findings,
        )

    # Settlement consistency

    async def check_settlement_consistency(self, chain: EVMChainConfiguration) -> ReconciliationCheckResult:
        counts = await self.settlement_service.count_operations_by_invoice(
            chain.key, statuses=[OperationStatus.FAILED, OperationStatus.FINAL]
        )
        invoice_ids_with_failed_sweep = sorted(
            {
                count.invoice_id
                for count in counts
                if count.kind == OperationKind.SWEEP and count.status == OperationStatus.FAILED
            }
        )
        invoice_ids_with_final_refund = sorted(
            {
                count.invoice_id
                for count in counts
                if count.kind == OperationKind.REFUND and count.status == OperationStatus.FINAL
            }
        )
        invoice_ids = sorted({*invoice_ids_with_failed_sweep, *invoice_ids_with_final_refund})
        states_by_invoice = {
            state.invoice_id: state
            for state in await self.invoice_reconciliation_service.list_settlement_states(invoice_ids)
        }
        operations_by_invoice: dict[str, list[OperationValue]] = {}
        for operation in await self.settlement_service.list_operations_for_invoices(invoice_ids):
            operations_by_invoice.setdefault(operation.invoice_id, []).append(operation)
        sweep_transactions_by_deposit = await self.invoice_reconciliation_service.list_deposit_sweep_transaction_hashes(
            chain.key,
            deposit_addresses=[
                states_by_invoice[invoice_id].deposit_address
                for invoice_id in invoice_ids_with_failed_sweep
                if invoice_id in states_by_invoice
            ],
        )
        found = [
            self.find_unapplied_failed_sweep_finding(
                invoice_id,
                state=states_by_invoice.get(invoice_id),
                operations=operations_by_invoice.get(invoice_id, []),
                sweep_transactions_by_deposit=sweep_transactions_by_deposit,
            )
            for invoice_id in invoice_ids_with_failed_sweep
        ] + [
            self.find_underpaid_refunded_in_full_finding(
                invoice_id,
                chain=chain,
                state=states_by_invoice.get(invoice_id),
                operations=operations_by_invoice.get(invoice_id, []),
            )
            for invoice_id in invoice_ids_with_final_refund
        ]
        return ReconciliationCheckResult(
            check_name="settlement_consistency",
            summary=f"{len(invoice_ids_with_failed_sweep)} invoices with a failed sweep, "
            f"{len(invoice_ids_with_final_refund)} with a final refund",
            findings=[finding for finding in found if finding is not None],
        )

    def find_unapplied_failed_sweep_finding(
        self,
        invoice_id: str,
        *,
        state: InvoiceSettlementState | None,
        operations: list[OperationValue],
        sweep_transactions_by_deposit: dict[str, set[str]],
    ) -> ReconciliationFinding | None:
        """A failed sweep on an invoice that is not ``sweep_blocked`` and has had no later sweep and no ``DepositSwept``
        since: the failure looks unapplied. None for a blocked or a since swept one."""
        if state is None or state.sweep_blocked:
            return None  # A blocked sweep is the outgoing operations check's.
        last_failed_sweep = self.get_last_failed_sweep(operations)
        if self.is_swept_after(
            last_failed_sweep,
            operations=operations,
            sweep_transactions=sweep_transactions_by_deposit.get(state.deposit_address, set()),
        ):
            return None
        return ReconciliationFinding(
            problem_key=f"sweep_failed_unblocked:{invoice_id}",
            invoice_id=invoice_id,
            message=f"Sweep {last_failed_sweep.operation_id} of {invoice_id} failed, but the invoice is not "
            "sweep_blocked and nothing swept its deposit since: the failure looks unapplied; check the "
            f"deposit, then `sweep-invoice {invoice_id}`.",
            columns={
                "invoice": invoice_id,
                "problem": "failed sweep, not blocked",
                "detail": f"sweep {last_failed_sweep.operation_id} failed",
            },
        )

    def get_last_failed_sweep(self, operations: list[OperationValue]) -> OperationValue:
        return max(
            (
                operation
                for operation in operations
                if operation.kind == OperationKind.SWEEP
                and operation.status == OperationStatus.FAILED
                and operation.failure_reason != OperationFailureReason.OPERATOR_KEY_FROZEN
            ),
            key=lambda operation: operation.operation_id,
        )

    def is_swept_after(
        self, failed_sweep: OperationValue, *, operations: list[OperationValue], sweep_transactions: set[str]
    ) -> bool:
        """Whether a later sweep was made, or a ``DepositSwept`` came from a transaction that is not an earlier sweep's:
        someone swept after the failure."""
        sweeps = [operation for operation in operations if operation.kind == OperationKind.SWEEP]
        if any(sweep.operation_id > failed_sweep.operation_id for sweep in sweeps):
            return True
        return bool(sweep_transactions - {sweep.transaction_hash for sweep in sweeps})

    def find_underpaid_refunded_in_full_finding(
        self,
        invoice_id: str,
        *,
        chain: EVMChainConfiguration,
        state: InvoiceSettlementState | None,
        operations: list[OperationValue],
    ) -> ReconciliationFinding | None:
        """An underpaid invoice whose final refunds in its own asset moved at least what it received: the refund's
        cancel looks missed. None otherwise."""
        if (
            state is None
            or state.status != InvoiceStatus.UNDERPAID.value
            or state.received_base_units <= 0
            or state.asset_symbol is None
        ):
            return None
        refunded_base_units = 0
        for operation in operations:
            if (
                operation.kind != OperationKind.REFUND
                or operation.status != OperationStatus.FINAL
                or operation.asset_symbol != state.asset_symbol
            ):
                continue
            moved_base_units = (
                operation.moved_base_units if operation.moved_base_units is not None else operation.amount_base_units
            )
            if moved_base_units is None:
                raise ValueError(f"refund {operation.operation_id} lacks its amount")
            refunded_base_units += moved_base_units
        if refunded_base_units < state.received_base_units:
            return None
        received_text = self.describe_amount(state.received_base_units, chain=chain, symbol=state.asset_symbol)
        # The received amount after it names the coin.
        refunded_text = (
            self.describe_amount(refunded_base_units, chain=chain, symbol=state.asset_symbol)
            .removesuffix(f" base units of {state.asset_symbol}")
            .removesuffix(f" {state.asset_symbol}")
        )
        return ReconciliationFinding(
            problem_key=f"underpaid_refunded:{invoice_id}",
            invoice_id=invoice_id,
            message=f"{invoice_id} is still underpaid, but its final refunds moved {refunded_text} of the "
            f"{received_text} it received: the refund's cancel looks missed.",
            columns={
                "invoice": invoice_id,
                "problem": "underpaid, refunded in full",
                "detail": f"{refunded_text} of {received_text}",
            },
        )

    # Stray money with no sender

    async def check_sender_less_stray_payments(self, chain: EVMChainConfiguration) -> ReconciliationCheckResult:
        rows = await self.invoice_reconciliation_service.list_sender_less_stray_payments(chain.key)
        findings: list[ReconciliationFinding] = []
        for row in rows:
            amount_text = self.describe_amount(row.amount_base_units, chain=chain, symbol=row.asset_symbol)
            findings.append(
                ReconciliationFinding(
                    problem_key=f"stray_without_sender:{row.id}",
                    invoice_id=row.invoice_id,
                    message=f"{amount_text} reached {row.invoice_id} with no sender (block {row.block_number}): "
                    "settle it with the payer, or prove its transaction with `record-stray-payment-from-transaction`.",
                    columns={
                        "row": str(row.id),
                        "invoice": row.invoice_id,
                        "amount": amount_text,
                        "block": str(row.block_number),
                        "final": "yes" if row.final else "no",
                    },
                )
            )
        return ReconciliationCheckResult(
            check_name="stray_without_sender", summary=f"{len(rows)} stray rows with no sender", findings=findings
        )

    # Automatic refunds waiting for a price

    async def check_deferred_automatic_refunds(self, chain: EVMChainConfiguration) -> ReconciliationCheckResult:
        now = datetime.now(UTC)
        deferred = await self.invoice_reconciliation_service.list_automatic_refunds_deferred_before(
            chain.key, deferred_before=now - DEFERRED_REFUND_MAXIMUM_AGE
        )
        findings = [
            ReconciliationFinding(
                problem_key=f"refund_deferred:{invoice_id}",
                invoice_id=invoice_id,
                message=f"{invoice_id}'s automatic refund has waited for a price for "
                f"{self.describe_seconds((now - deferred_since).total_seconds())}.",
                columns={
                    "invoice": invoice_id,
                    "deferred since": deferred_since.isoformat(),
                    "waited": self.describe_seconds((now - deferred_since).total_seconds()),
                },
            )
            for invoice_id, deferred_since in deferred.items()
        ]
        return ReconciliationCheckResult(
            check_name="deferred_automatic_refunds",
            summary=f"{len(deferred)} deferred longer than {int(DEFERRED_REFUND_MAXIMUM_AGE.total_seconds() // 60)} "
            "min",
            findings=findings,
        )
