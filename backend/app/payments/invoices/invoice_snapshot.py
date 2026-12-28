from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.payments.accounts.models import SellerSupportContact
from app.payments.chains.models import AssetConfiguration, ChainConfiguration
from app.payments.invoices.tables import (
    DepositSweepEvent,
    Invoice,
    InvoicePayment,
    InvoiceStrayPayment,
    MoneroPayment,
)
from app.payments.price_quotes.models import ChainPrices, QuoteValue
from app.payments.settlements.models import OperationValue


class InvoiceSnapshot(BaseModel):
    """Everything the resource is built from, read in one go."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    invoice: Invoice
    # None while the operator has the invoice's chain switched off: its coins and their decimals are unknown then.
    chain: ChainConfiguration | None
    # The picked coin as the chain configures it; None until a coin is picked.
    asset: AssetConfiguration | None
    payments: list[InvoicePayment]
    # Money in assets the invoice did not ask for (INC-001); never counted.
    stray_payments: list[InvoiceStrayPayment]
    sweep_events: list[DepositSweepEvent]
    operations: list[OperationValue]
    latest_quote: QuoteValue | None
    # None when no feed answered.
    prices: ChainPrices | None
    # While the invoice awaits its pick: every offered chain still switched on and, of those, the ones whose feeds
    # answered (PLAN.md section 15); empty otherwise.
    offered_chains: dict[str, ChainConfiguration]
    option_prices_by_chain: dict[str, ChainPrices]
    minimum_refund_usd: Decimal
    public_base_url: str
    # True only on the operator accounts' own invoices paying the operator's own address
    # (``RefundEligibilityService.pays_the_operator``): the float refunds only money that went to the operator.
    float_refunds_allowed: bool
    # The invoice's account's support contact; None signed out or unset.
    seller_support_contact: SellerSupportContact | None
    # A Monero invoice's outputs as the scanner sidecar wrote them (PLAN.md section 14); empty on every EVM invoice.
    monero_payments: list[MoneroPayment]
