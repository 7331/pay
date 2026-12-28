from datetime import UTC, datetime


class CSVTimeFormatter:
    """Writes a time, or a block's, as a cell of the CSV export; an unknown one is an empty cell."""

    def format_time(self, moment: datetime | None) -> str:
        return moment.astimezone(UTC).isoformat().replace("+00:00", "Z") if moment is not None else ""

    def format_block_time(self, block_timestamp: int | None) -> str:
        return self.format_time(datetime.fromtimestamp(block_timestamp, tz=UTC)) if block_timestamp is not None else ""
