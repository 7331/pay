from decimal import Decimal


class AccuracyPercentFormatter:
    """Writes an accepted shortfall as the API sends it: `1`, `0.5`, `2.25`."""

    def format_percent(self, accuracy_percent: Decimal) -> str:
        return format(accuracy_percent.normalize(), "f")
