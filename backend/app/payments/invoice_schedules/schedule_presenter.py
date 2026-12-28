from datetime import UTC, datetime
from decimal import Decimal

from app.payments.chains.accuracy_percent_formatter import AccuracyPercentFormatter
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.service import ChainsService
from app.payments.invoice_schedules.enums import ScheduleStatus
from app.payments.invoice_schedules.models import ScheduleResponse
from app.payments.invoice_schedules.schedule_facts_service import InvoiceScheduleFactsService
from app.payments.invoice_schedules.tables import InvoiceSchedule
from app.payments.invoices.invoice_price_presenter import InvoicePricePresenter
from app.payments.invoices.models import InvoicePrice
from app.payments.invoices.offered_chains import FIAT_CURRENCIES
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class InvoiceSchedulePresenter:
    """A schedule as its account sees it."""

    def __init__(self, chains_service: ChainsService) -> None:
        self.chains_service = chains_service
        self.chain_facts_service = ChainFactsService()
        self.schedule_facts_service = InvoiceScheduleFactsService()

    def present_invoice_schedule(self, invoice_schedule: InvoiceSchedule) -> ScheduleResponse:
        status = ScheduleStatus(invoice_schedule.status)
        return ScheduleResponse(
            id=invoice_schedule.id,
            status=status,
            interval=self.schedule_facts_service.get_interval(invoice_schedule),
            starts_at=invoice_schedule.starts_at,
            ends_after_invoice_count=invoice_schedule.ends_after_invoice_count,
            ends_at=invoice_schedule.ends_at,
            next_period_start=self.schedule_facts_service.find_next_billed_period_start(
                invoice_schedule, now=datetime.now(UTC)
            )
            if status is ScheduleStatus.ACTIVE
            else None,
            created_invoice_count=invoice_schedule.created_invoice_count,
            last_invoice_created_at=invoice_schedule.last_invoice_created_at,
            last_failure_code=invoice_schedule.last_failure_code,
            last_failure_at=invoice_schedule.last_failure_at,
            price=self.present_price(invoice_schedule),
            accepted_assets=self.resolve_accepted_assets(invoice_schedule),
            destination_address=invoice_schedule.destination_address,
            note=invoice_schedule.note,
            metadata=invoice_schedule.private_metadata,
            order_id_prefix=self.schedule_facts_service.get_order_id_prefix(invoice_schedule),
            lifetime_seconds=invoice_schedule.lifetime_seconds,
            underpayment_tolerance_percent=(
                AccuracyPercentFormatter().format_percent(invoice_schedule.accuracy_percent)
                if invoice_schedule.accuracy_percent is not None
                else None
            ),
            return_url=invoice_schedule.return_url,
            success_url=invoice_schedule.success_url,
            callback_url=invoice_schedule.callback_url,
            paused_at=invoice_schedule.paused_at,
            ended_at=invoice_schedule.ended_at,
            created_at=invoice_schedule.created_at,
            updated_at=invoice_schedule.updated_at,
        )

    def present_price(self, invoice_schedule: InvoiceSchedule) -> InvoicePrice:
        """Written as its invoices write it: two decimals in ``USD`` or ``EUR``, no trailing zeros in a coin."""
        amount = Decimal(invoice_schedule.amount)
        if invoice_schedule.currency in FIAT_CURRENCIES:
            return InvoicePricePresenter().present_fiat_price(amount, fiat_currency=invoice_schedule.currency)
        return InvoicePrice(
            amount=DecimalAmountFormatter().format_decimal_text(amount), currency=invoice_schedule.currency
        )

    def resolve_accepted_assets(self, invoice_schedule: InvoiceSchedule) -> dict[str, list[str]]:
        """Each offered network's coins: its own list, else the row's shared coins it has. A network the gateway filled
        in that has none of them is not offered, so it is left out."""
        accepted_assets: dict[str, list[str]] = {}
        for chain_key in invoice_schedule.chain_keys:
            own_symbols = (invoice_schedule.assets_by_chain or {}).get(chain_key)
            chain = self.chains_service.chains_by_key.get(chain_key)
            symbols = invoice_schedule.assets if own_symbols is None else own_symbols
            if chain is not None:
                # As the network spells them, each once, as an invoice offers them.
                symbols = list(
                    dict.fromkeys(
                        asset.symbol
                        for symbol in symbols
                        if (asset := self.chain_facts_service.find_asset(chain, symbol=symbol)) is not None
                    )
                )
            if symbols:
                accepted_assets[chain_key] = symbols
        return accepted_assets
