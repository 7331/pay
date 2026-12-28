"""Checks that Postgres still copies its changes off this machine: when it cannot, the disk fills up and the database
stops. We report it when copying keeps failing, and when it hangs, because Postgres records no failure for that. An idle
server with nothing to copy is fine."""

from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.postgres.models import WalArchiverStatus
from app.infrastructure.postgres.wal_archiver import WalArchiverStatusReader
from app.payments.chain_watcher.models import ReconciliationCheckResult, ReconciliationFinding
from app.shared.durations import DurationDescriber

WAL_ARCHIVING_FAILING_AFTER = timedelta(minutes=5)
# Fifteen archive_timeout periods: about 15 segments (240 MB) waiting.
WAL_ARCHIVING_STALLED_AFTER = timedelta(minutes=15)
BYTES_PER_MEGABYTE = 1024 * 1024


class WalArchivingCheckService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def check_wal_archiving(self) -> ReconciliationCheckResult:
        status = await WalArchiverStatusReader(self.session).read_status()
        if status.archive_mode == "off":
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
                    invoice_id=None,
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
                    invoice_id=None,
                    message="WAL archiving has stalled with no failure recorded (archive_command hanging?): last "
                    f"success {self.describe_age(status.last_archived_time, now=now)}. {consequence}",
                    columns=columns,
                )
            )
        return ReconciliationCheckResult(check_name="wal_archiving", summary=summary, findings=findings)

    def describe_waiting_segments(self, status: WalArchiverStatus) -> str:
        if status.ready_segment_count is None:
            return "waiting segments not listable by this role"
        megabytes = status.ready_segment_count * status.wal_segment_size_bytes // BYTES_PER_MEGABYTE
        return f"{status.ready_segment_count} segments ({megabytes} MB) waiting"

    def describe_age(self, moment: datetime | None, *, now: datetime) -> str:
        return (
            "never" if moment is None else f"{DurationDescriber().describe_seconds((now - moment).total_seconds())} ago"
        )
