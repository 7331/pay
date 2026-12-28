from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_CEILING, Context, Decimal, InvalidOperation
from http import HTTPStatus

from fastapi import HTTPException

from app.shared.enums import RequestErrorCode

# Above every real amount and inside every amount column: fiat numeric(20,2), link amounts numeric(38,18). A wire amount
# past it was a 500 from the database (2026-10-09).
MAXIMUM_WIRE_AMOUNT = Decimal(10) ** 15
# Python rounds decimals to 28 digits unless told otherwise. Shifting the decimal point under this context keeps every
# digit (https://docs.python.org/3/library/decimal.html#decimal-faq).
EXACT_DECIMALS = Context(prec=MAX_PREC, Emax=MAX_EMAX, Emin=MIN_EMIN)


class BaseUnitConverter:
    """Decimal amounts from the wire to integer base units, exactly (never a float)."""

    def parse_decimal_amount(self, text: str) -> Decimal:
        """A positive decimal from the wire; anything else (an exponent, NaN, a sign) is a 400."""
        try:
            amount = Decimal(text)
        except InvalidOperation as error:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_INVALID) from error
        if "e" in text.lower() or not amount.is_finite() or not 0 < amount < MAXIMUM_WIRE_AMOUNT:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_INVALID)
        return amount

    def to_base_units(self, amount: Decimal, *, decimals: int) -> int:
        """A decimal amount of an asset in its base units; more decimals than the asset has is a 400."""
        if (scaled := amount.scaleb(decimals, context=EXACT_DECIMALS)) != scaled.to_integral_value():
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS
            )
        return int(scaled)

    def ceil_to_base_units(self, amount: Decimal, *, decimals: int, quote_decimals: int) -> int:
        """Rounded up to ``quote_decimals`` places, then in base units: a quote never asks for less than the fiat
        amount and stays short enough to type (20.01 USDC, 56.9030 POL, not 56.902925076750116716)."""
        quote_units = amount.scaleb(quote_decimals, context=EXACT_DECIMALS).to_integral_value(rounding=ROUND_CEILING)
        return int(quote_units) * 10 ** (decimals - quote_decimals)
