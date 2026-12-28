"""Amounts written the way the gateway's pages write them (the frontend's amount_formatting.ts)."""

from decimal import ROUND_HALF_UP, ROUND_UP, Decimal


class PageAmounts:
    """What a page shows for an amount the API gave as decimal text."""

    def format_amount(self, decimal_text: str) -> str:
        """formatDecimalForDisplay: the whole part grouped, at most six places (half up), a shorter fraction kept at its
        own width, at least two places."""
        return self.format_rounded(decimal_text, rounding=ROUND_HALF_UP)

    def format_amount_to_send(self, decimal_text: str) -> str:
        """formatAmountToSendForDisplay: like ``format_amount``, but rounded up at six places, so a payer typing the
        shown figure never comes up short."""
        return self.format_rounded(decimal_text, rounding=ROUND_UP)

    def format_rounded(self, decimal_text: str, *, rounding: str) -> str:
        whole_part, _, fraction_part = decimal_text.partition(".")
        if len(fraction_part) > 6:
            rounded = Decimal(decimal_text).quantize(Decimal("0.000001"), rounding=rounding)
            whole_part, _, fraction_part = str(rounded).partition(".")
        return f"{int(whole_part):,}.{fraction_part.ljust(2, '0')}"

    def pad_decimal_places(self, decimal_text: str, *, places: int) -> str:
        """ "23.9831" to 5 places is "23.98310", as the underpaid screen lines up the rest and what arrived."""
        whole_part, _, fraction_part = decimal_text.partition(".")
        return f"{whole_part}.{fraction_part.ljust(places, '0')}"

    def format_fiat(self, amount_text: str, *, currency: str) -> str:
        return {"USD": "$", "EUR": "€"}[currency] + f"{Decimal(amount_text):,.2f}"
