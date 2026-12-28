from pay_7331.invoices.models import PriceBody
from pay_7331.models import PriceInput
from pay_7331.transport.amount_formatter import AmountFormatter


class PriceBodyBuilder:
    def build_price_body(self, price: PriceInput) -> PriceBody:
        return PriceBody.model_validate({**price, "amount": AmountFormatter().format_amount(price["amount"])})
