from decimal import Decimal

from pay_7331.models import Amount


class AmountFormatter:
    """Writes an amount as the plain decimal string the API takes."""

    def format_amount(self, amount: Amount) -> str:
        match amount:
            case bool() | float():
                raise TypeError("an amount is a str, Decimal or int: a float could not be exact")
            case Decimal():
                # Never an exponent, which the API refuses.
                return format(amount, "f")
            case _:
                return str(amount)
