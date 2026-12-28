"""Alerts the host raises when its backup or restore drill fails. The text is fixed for each kind, so nothing secret
from the host reaches the operator's activity page."""

from app.payments.chain_watcher.enums import HostOperatorAlertKind

# systemd's $MONITOR_SERVICE_RESULT / $SERVICE_RESULT, $..._EXIT_CODE and $..._EXIT_STATUS words, e.g.
# "result=exit-code code=exited status=1" (https://github.com/systemd/systemd/blob/main/man/systemd.exec.xml).
HOST_OPERATOR_ALERT_DETAIL_PATTERN = r"^[A-Za-z0-9=._:-]+( [A-Za-z0-9=._:-]+)*$"
HOST_OPERATOR_ALERT_DETAIL_MAXIMUM_LENGTH = 120

HOST_OPERATOR_ALERT_MESSAGES: dict[HostOperatorAlertKind, str] = {
    HostOperatorAlertKind.BACKUP_FAILED: "The hourly Postgres backup did not complete, so the newest dump or the WAL "
    "archive check is not proven in R2. On the host: `journalctl -u pay-7331-backup` says why; "
    "/var/lib/pay-7331/backup-failed stays until a backup succeeds.",
    HostOperatorAlertKind.BACKUP_RESTORE_DRILL_FAILED: "The weekly backup restore drill did not pass: the newest "
    "backup may not restore. On the host: `journalctl -u pay-7331-backup-verify` says why; "
    "/var/lib/pay-7331/backup-verify-failed stays until a drill passes.",
}
