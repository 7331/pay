"""The chain watcher's enums."""

from enum import StrEnum


class CursorStream(StrEnum):
    # The last finalized block whose readings were applied.
    FINALIZED_HEAD = "finalized_head"
    # DepositSwept logs are read up to here (always a finalized block).
    DEPOSIT_SWEPT_LOGS = "deposit_swept_logs"
    # Token Transfer logs to watched deposits are read up to here (a latest block).
    TOKEN_TRANSFER_LOGS = "token_transfer_logs"  # noqa: S105  # a stream name, not a secret


class RescanTier(StrEnum):
    """The rescan's two tiers (``rescan_service.py``, 2026-10-13), each with its own pass and interval."""

    # Invoices younger than `recent_deposit_window_seconds`, or not closed yet: every `rescan_interval_seconds`.
    RECENT = "recent"
    # Every other deposit ever made: every `old_deposit_rescan_interval_seconds`.
    OLD = "old"


class StaticDepositScanTier(StrEnum):
    """The static deposit scan's two tiers (``static_deposit_scan_service.py``), each with its own pass and interval."""

    # Addresses made or paid within `static_deposit_hot_window_seconds`.
    HOT = "hot"
    # Every other address.
    COLD = "cold"


class OperatorAlertOutcome(StrEnum):
    """What ``OperatorAlertRecorder.record_new_findings`` did."""

    # Every problem was alerted before and no reminder is due.
    NOTHING_DUE = "nothing_due"
    # Logged, but there is no operator account to record it on.
    LOGGED_ONLY = "logged_only"
    # At least one alert or reminder is on the operator account.
    RECORDED = "recorded"


class HostOperatorAlertKind(StrEnum):
    """What failed on the host (``record-operator-alert``)."""

    BACKUP_FAILED = "backup_failed"
    BACKUP_RESTORE_DRILL_FAILED = "backup_restore_drill_failed"
