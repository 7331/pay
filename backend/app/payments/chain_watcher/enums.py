"""The chain watcher's enums."""

from enum import StrEnum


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


class HostOperatorAlertKind(StrEnum):
    """What failed on the host (``host_operator_alerts.py``)."""

    BACKUP_FAILED = "backup_failed"
    BACKUP_RESTORE_DRILL_FAILED = "backup_restore_drill_failed"
