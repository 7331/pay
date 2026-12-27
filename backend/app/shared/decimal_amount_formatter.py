from decimal import Decimal


class DecimalAmountFormatter:
    """Integer base units as decimal strings, exactly (PLAN.md section 4: never a float)."""

    def format_base_units(self, base_units: int, *, decimals: int) -> str:
        """``201946000000000000000`` with 18 decimals is ``"201.946"``: no exponent, no trailing zeros."""
        text = format(Decimal(base_units).scaleb(-decimals), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    def format_decimal_text(self, value: Decimal) -> str:
        """``Decimal("1.50")`` is ``"1.5"``: no exponent, no trailing zeros, for prices and rates on the wire."""
        return format(value.normalize(), "f")

    def format_base_units_for_reading(self, base_units: int, *, decimals: int, maximum_decimals: int = 6) -> str:
        """For a sentence a person reads: at most ``maximum_decimals`` places, cut, never rounded up (an alert's
        ``0.006900112536391818`` ETH reads ``0.0069``)."""
        cut_base_units = base_units - base_units % 10 ** max(decimals - maximum_decimals, 0)
        return self.format_base_units(cut_base_units, decimals=decimals)

    def to_scientific_text(self, base_units: int) -> str:
        """EIP-681's number form for a ``value``: ``101946000000000000000`` is ``1.01946e20``."""
        if base_units == 0:
            return "0"
        digits = str(base_units)
        significant = digits.rstrip("0")
        exponent = len(digits) - 1
        mantissa = significant[0] + ("." + significant[1:] if len(significant) > 1 else "")
        return f"{mantissa}e{exponent}"
