from decimal import ROUND_CEILING, Decimal, InvalidOperation
from http import HTTPStatus

from fastapi import HTTPException

from app.shared.enums import RequestErrorCode

# Above every real amount and inside every amount column: fiat numeric(20,2), link amounts numeric(38,18). A wire amount
# past it was a 500 from the database (2026-10-09).
MAXIMUM_WIRE_AMOUNT = Decimal(10) ** 15


class BaseUnitConverter:
    """Decimal amounts from the wire to integer base units, exactly (PLAN.md section 4: never a float)."""

    def parse_decimal_amount(self, text: str) -> Decimal:
        """A positive decimal from the wire; anything else (an exponent, NaN, a sign) is a 400."""
        try:
            amount = Decimal(text)
        except InvalidOperation as error:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_INVALID) from error
        if not amount.is_finite() or amount <= 0 or "e" in text.lower():
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_INVALID)
        if amount >= MAXIMUM_WIRE_AMOUNT:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_INVALID)
        return amount

    def to_base_units(self, amount: Decimal, *, decimals: int) -> int:
        """A decimal amount of an asset in its base units; more decimals than the asset has is a 400."""
        scaled = amount.scaleb(decimals)
        if scaled != scaled.to_integral_value():
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS
            )
        return int(scaled)

    def ceil_to_base_units(self, amount: Decimal, *, decimals: int, quote_decimals: int) -> int:
        """Rounded up to ``quote_decimals`` places, then in base units: a quote never asks for less than the fiat
        amount and stays short enough to type (20.01 USDC, 56.9030 POL, not 56.902925076750116716)."""
        return int(amount.scaleb(quote_decimals).to_integral_value(rounding=ROUND_CEILING)) * 10 ** (
            decimals - quote_decimals
        )
