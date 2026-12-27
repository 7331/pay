from datetime import UTC, datetime

from app.shared.timestamps import UtcTimestampFormatter


class CsvTimeFormatter:
    """Writes a time, or a block's, as a cell of the CSV export; an unknown one is an empty cell."""

    def __init__(self) -> None:
        self.utc_timestamp_formatter = UtcTimestampFormatter()

    def format_time(self, moment: datetime | None) -> str:
        return self.utc_timestamp_formatter.format_utc_timestamp(moment) if moment is not None else ""

    def format_block_time(self, block_timestamp: int | None) -> str:
        return self.format_time(datetime.fromtimestamp(block_timestamp, tz=UTC)) if block_timestamp is not None else ""
