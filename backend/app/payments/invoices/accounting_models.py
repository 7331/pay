"""What the accounting functions take and give."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class CreditPrices(BaseModel):
    """Prices a credit is valued at: fiat units (of a fiat invoice's currency, None on a coin-priced invoice) and USD,
    each per whole asset unit."""

    model_config = ConfigDict(frozen=True)

    asset_price_usd: Decimal
    asset_price_in_fiat: Decimal | None = None


class SenderRefundable(BaseModel):
    """What one sender may get back in one coin: its final money less the refunds that moved or may still move."""

    model_config = ConfigDict(frozen=True)

    sender: str
    sender_has_code: bool
    refundable_base_units: int


class RefundableSplit(BaseModel):
    model_config = ConfigDict(frozen=True)

    senders: list[SenderRefundable]
    unknown_sender_base_units: int
