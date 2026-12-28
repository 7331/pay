"""An account's invoice schedules. The watcher makes a period's invoice and moves the schedule on in one transaction
under the schedule's lock, so a period is billed at most once. Period n starts n intervals after the schedule's start,
in UTC and never counted from the period before, so a monthly schedule on the 31st bills on 28 February and on 31 March
again."""

import calendar
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.accounts.models import AccountAccess, AccountAPITokenAccess
from app.payments.accounts.preferences_service import AccountPreferencesService
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration
from app.payments.invoice_schedules.enums import InvoiceScheduleErrorCode, ScheduleInterval, ScheduleStatus
from app.payments.invoice_schedules.models import (
    DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS,
    CreateScheduleRequest,
    SchedulePageResponse,
    ScheduleResponse,
)
from app.payments.invoice_schedules.repository import InvoiceScheduleRepository
from app.payments.invoice_schedules.tables import InvoiceSchedule
from app.payments.invoices.account_invoice_offer_resolver import AccountInvoiceOfferResolver
from app.payments.invoices.enums import InvoiceCreationChannel, InvoiceErrorCode, InvoiceEventType
from app.payments.invoices.invoice_amount_rules import InvoiceAmountRules
from app.payments.invoices.invoice_cursor_codec import InvoiceCursorCodec
from app.payments.invoices.invoice_price_presenter import InvoicePricePresenter
from app.payments.invoices.models import InvoicePageResponse, InvoicePrice, NewInvoice
from app.payments.invoices.offered_chains import FIAT_CURRENCIES, OfferedChainsResolver
from app.payments.invoices.service import InvoiceService
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.decimal_amount_formatter import DecimalAmountFormatter
from app.shared.enums import RequestErrorCode
from app.shared.identifiers import PublicIDGenerator

logger = structlog.get_logger(__name__)

ENDED_SCHEDULE_ERROR_CODES = {
    ScheduleStatus.CANCELLED: InvoiceScheduleErrorCode.SCHEDULE_CANCELLED,
    ScheduleStatus.COMPLETED: InvoiceScheduleErrorCode.SCHEDULE_COMPLETED,
}
DAYS_PER_INTERVAL = {ScheduleInterval.DAILY: 1, ScheduleInterval.WEEKLY: 7}
MONTHS_PER_YEAR = 12
# Seconds until the next attempt after 1, 2, ... failures in a row; the last repeats. A period whose retries run past
# the next period's start is skipped for that one.
RETRY_IN_SECONDS_BY_FAILURES = [60, 120, 300, 900, 1800, 3600]


class InvoiceScheduleService:
    """An account's invoice schedules and the watcher's billing of their due periods, on one session."""

    def __init__(self, session: AsyncSession, *, invoice_service: InvoiceService) -> None:
        self.repository = InvoiceScheduleRepository(session=session)
        self.invoice_service = invoice_service
        self.chains_service = invoice_service.chains_service
        self.account_preferences_service = AccountPreferencesService(session, chains_service=self.chains_service)

    # The periods

    def compute_period_start(self, invoice_schedule: InvoiceSchedule, *, period_index: int) -> datetime:
        """When period ``period_index`` (0 is the first) starts."""
        starts_at = invoice_schedule.starts_at.astimezone(UTC)
        if (interval := ScheduleInterval(invoice_schedule.billing_interval)) is not ScheduleInterval.MONTHLY:
            return starts_at + timedelta(days=DAYS_PER_INTERVAL[interval] * period_index)
        year, month_zero_based = divmod(
            starts_at.year * MONTHS_PER_YEAR + (starts_at.month - 1) + period_index, MONTHS_PER_YEAR
        )
        month = month_zero_based + 1
        return starts_at.replace(year=year, month=month, day=min(starts_at.day, calendar.monthrange(year, month)[1]))

    def find_latest_started_period_index(self, invoice_schedule: InvoiceSchedule, *, now: datetime) -> int | None:
        """The newest period whose start is at or before ``now``; None before the first one starts. Computed, not
        counted, so a schedule paused for years costs nothing."""
        starts_at = invoice_schedule.starts_at.astimezone(UTC)
        if now < starts_at:
            return None
        if (interval := ScheduleInterval(invoice_schedule.billing_interval)) is not ScheduleInterval.MONTHLY:
            return (now - starts_at) // timedelta(days=DAYS_PER_INTERVAL[interval])
        now = now.astimezone(UTC)
        period_index = (now.year - starts_at.year) * MONTHS_PER_YEAR + (now.month - starts_at.month)
        # The clamped day (or the time of day) of this month's period may still be ahead.
        while period_index > 0 and self.compute_period_start(invoice_schedule, period_index=period_index) > now:
            period_index -= 1
        return period_index

    def find_first_period_index_from(self, invoice_schedule: InvoiceSchedule, *, moment: datetime) -> int:
        """The first period starting at or after ``moment`` (a resumed schedule bills from there)."""
        if (latest_started := self.find_latest_started_period_index(invoice_schedule, now=moment)) is None:
            return 0
        if self.compute_period_start(invoice_schedule, period_index=latest_started) == moment:
            return latest_started
        return latest_started + 1

    def find_due_period_index(self, invoice_schedule: InvoiceSchedule, *, now: datetime) -> int | None:
        """The newest started period that starts before the schedule's end date; None before the first one starts."""
        if invoice_schedule.ends_at is not None:
            now = min(now, invoice_schedule.ends_at - datetime.resolution)
        return self.find_latest_started_period_index(invoice_schedule, now=now)

    def find_next_billed_period_start(self, invoice_schedule: InvoiceSchedule, *, now: datetime) -> datetime:
        """The start of the period the next invoice bills, as the runner picks it: the due period once it is at or past
        ``next_period_index`` (so a fresh schedule shows period 0, due now, and a skipped or failing period never
        shows), else ``next_period_index``'s start, still to come."""
        next_period_index = invoice_schedule.next_period_index
        if (due_period_index := self.find_due_period_index(invoice_schedule, now=now)) is not None:
            next_period_index = max(next_period_index, due_period_index)
        return self.compute_period_start(invoice_schedule, period_index=next_period_index)

    def has_reached_its_end(self, invoice_schedule: InvoiceSchedule) -> bool:
        """No more invoices: its count is made, or its next period would start at or after its end date."""
        if invoice_schedule.ends_after_invoice_count is not None:
            return invoice_schedule.created_invoice_count >= invoice_schedule.ends_after_invoice_count
        return (
            invoice_schedule.ends_at is not None
            and self.compute_period_start(invoice_schedule, period_index=invoice_schedule.next_period_index)
            >= invoice_schedule.ends_at
        )

    def build_order_id(self, invoice_schedule: InvoiceSchedule, *, period_start: datetime) -> str:
        """The prefix, else the schedule's id, and the period start's UTC day: ``sch_...-20261021``."""
        return f"{invoice_schedule.order_id_prefix or invoice_schedule.id}-{period_start.astimezone(UTC):%Y%m%d}"

    # Presenting

    def present_invoice_schedule(self, invoice_schedule: InvoiceSchedule) -> ScheduleResponse:
        """A schedule as its account sees it."""
        status = ScheduleStatus(invoice_schedule.status)
        return ScheduleResponse(
            id=invoice_schedule.id,
            status=status,
            interval=ScheduleInterval(invoice_schedule.billing_interval),
            starts_at=invoice_schedule.starts_at,
            ends_after_invoice_count=invoice_schedule.ends_after_invoice_count,
            ends_at=invoice_schedule.ends_at,
            next_period_start=self.find_next_billed_period_start(invoice_schedule, now=datetime.now(UTC))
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
            order_id_prefix=invoice_schedule.order_id_prefix or invoice_schedule.id,
            lifetime_seconds=invoice_schedule.lifetime_seconds,
            underpayment_tolerance_percent=(
                DecimalAmountFormatter().format_decimal_text(invoice_schedule.accuracy_percent)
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
        symbols_by_chain = invoice_schedule.assets_by_chain or {}
        accepted_assets: dict[str, list[str]] = {}
        for chain_key in invoice_schedule.chain_keys:
            symbols = symbols_by_chain.get(chain_key, invoice_schedule.assets)
            if (chain := self.chains_service.chains_by_key.get(chain_key)) is not None:
                # As the network spells them, each once, as an invoice offers them.
                symbols = list(
                    dict.fromkeys(
                        asset.symbol
                        for symbol in symbols
                        if (asset := ChainFactsService().find_asset(chain, symbol=symbol)) is not None
                    )
                )
            if symbols:
                accepted_assets[chain_key] = symbols
        return accepted_assets

    async def get_account_invoice_schedule(
        self, invoice_schedule_id: str, *, account_id: int, lock: bool = False
    ) -> InvoiceSchedule:
        """The account's own schedule; another's is not found, as if it did not exist."""
        invoice_schedule = await self.repository.find_invoice_schedule(invoice_schedule_id, lock=lock)
        if invoice_schedule is None or invoice_schedule.account_id != account_id:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=InvoiceScheduleErrorCode.SCHEDULE_NOT_FOUND)
        return invoice_schedule

    # The account

    async def create_invoice_schedule(
        self,
        schedule_request: CreateScheduleRequest,
        *,
        account_access: AccountAccess | AccountAPITokenAccess,
        maximum_schedules: int,
    ) -> ScheduleResponse:
        """Makes the schedule after the checks its first invoice would get, except the price, which each invoice quotes
        when it is due. Every offered chain must answer now, since the runner does not check the destination again.
        Made in the browser at a fiat amount, each offered chain's coins become the account's starting coins there."""
        amount = BaseUnitConverter().parse_decimal_amount(schedule_request.price.amount)
        currency = schedule_request.price.currency.upper()
        is_fiat = currency in FIAT_CURRENCIES
        if is_fiat:
            InvoiceAmountRules().raise_if_fiat_amount_is_invalid(amount)
        starts_at, ends_at = self.resolve_schedule_window(schedule_request)
        account_id = account_access.account_id
        offer = AccountInvoiceOfferResolver().resolve_account_invoice_offer(
            schedule_request.accepted_assets,
            invoiceable_evm_chain_keys=self.invoice_service.list_invoiceable_evm_chain_keys()
            if schedule_request.accepted_assets is None
            else [],
            currency=currency,
            accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
        )
        offered = OfferedChainsResolver(self.chains_service).resolve_offered_assets(
            chain_keys=offer.chain_keys,
            asset_symbols=offer.assets,
            assets_by_chain=offer.assets_by_chain,
            defaulted_chains=offer.defaulted_chains,
        )
        offered_chains = self.list_schedule_offered_evm_chains(list(offered))
        if not is_fiat:
            # As its network spells it (``USDC.e``), like the schedule's invoices.
            currency = self.get_only_offered_asset(offered, currency=currency, amount=amount).symbol
        destination_address, _ = await self.invoice_service.evm_deposit_targets.check_destination_on_offered_chains(
            schedule_request.destination_address or account_access.payout_address,
            chains=offered_chains,
            allow_contract_destination=schedule_request.allow_contract_destination,
            defaulted_chains=False,
        )
        if schedule_request.callback_url is not None:
            await self.invoice_service.invoice_creation.check_callback_url(
                schedule_request.callback_url, account_id=account_id
            )
        await self.repository.lock_account_invoice_schedule_creation(account_id)
        if await self.repository.count_live_account_invoice_schedules(account_id) >= maximum_schedules:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.TOO_MANY_SCHEDULES)
        new_schedule = InvoiceSchedule(
            id=PublicIDGenerator().generate_public_id("sch_"),
            account_id=account_id,
            status=ScheduleStatus.ACTIVE.value,
            amount=format(amount, "f"),
            currency=currency,
            chain_keys=offer.chain_keys,
            defaulted_chains=offer.defaulted_chains,
            assets=[currency] if offer.assets else [],
            assets_by_chain=offer.assets_by_chain,
            destination_address=destination_address,
            note=schedule_request.note,
            private_metadata=schedule_request.metadata,
            order_id_prefix=schedule_request.order_id_prefix,
            lifetime_seconds=schedule_request.lifetime_seconds,
            accuracy_percent=schedule_request.underpayment_tolerance_percent,
            return_url=schedule_request.return_url,
            success_url=schedule_request.success_url,
            callback_url=schedule_request.callback_url,
            billing_interval=schedule_request.interval.value,
            starts_at=starts_at,
            ends_after_invoice_count=schedule_request.ends_after_invoice_count,
            ends_at=ends_at,
            next_period_index=0,
            next_attempt_at=starts_at,
            created_invoice_count=0,
            consecutive_failure_count=0,
        )
        await self.raise_if_order_id_prefix_is_taken(new_schedule, account_id=account_id)
        invoice_schedule = await self.repository.insert_invoice_schedule(new_schedule)
        logger.info(
            "Invoice schedule created",
            invoice_schedule_id=invoice_schedule.id,
            interval=schedule_request.interval.value,
        )
        match account_access:
            case AccountAccess() if is_fiat:
                await self.account_preferences_service.save_accepted_asset_symbols(
                    account_access,
                    accepted_asset_symbols_by_chain={
                        chain_key: [asset.symbol for asset in chain_assets]
                        for chain_key, chain_assets in offered.items()
                    },
                )
            case _:
                pass
        return self.present_invoice_schedule(invoice_schedule)

    def resolve_schedule_window(self, schedule_request: CreateScheduleRequest) -> tuple[datetime, datetime | None]:
        """When the schedule starts (now when not given) and ends, in UTC; an end date next to
        ``ends_after_invoice_count``, or at or before the start, is a 400."""
        starts_at = (schedule_request.starts_at or datetime.now(UTC)).astimezone(UTC)
        if schedule_request.ends_at is None:
            return starts_at, None
        if schedule_request.ends_after_invoice_count is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CONFLICTING_FIELDS)
        if (ends_at := schedule_request.ends_at.astimezone(UTC)) <= starts_at:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.TIME_RANGE_INVALID)
        return starts_at, ends_at

    def get_only_offered_asset(
        self, offered: dict[str, list[AssetConfiguration]], *, currency: str, amount: Decimal
    ) -> AssetConfiguration:
        """The one coin a coin-priced schedule offers, on the one network that has it; the amount must be worth
        sweeping."""
        match list(offered.values()):
            case [[asset]] if asset.symbol.casefold() == currency.casefold():
                InvoiceAmountRules().raise_if_below_minimum_sweep(
                    BaseUnitConverter().to_base_units(amount, decimals=asset.decimals), asset=asset
                )
                return asset
            case _:
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CRYPTO_PRICE_NEEDS_ONE_ASSET
                )

    def list_schedule_offered_evm_chains(self, offered_chain_keys: list[str]) -> list[EVMChainConfiguration]:
        """The offered chains; one that is no EVM chain, or has no deposit factory configured, is a 400."""
        offered_chains: list[EVMChainConfiguration] = []
        for chain_key in offered_chain_keys:
            chain = self.chains_service.get_chain(chain_key)
            match chain:
                case EVMChainConfiguration():
                    if chain_key not in self.invoice_service.wiring.factory_clients:
                        raise HTTPException(
                            status_code=HTTPStatus.BAD_REQUEST, detail=ChainErrorCode.FACTORY_NOT_DEPLOYED
                        )
                    offered_chains.append(chain)
                case _:
                    raise HTTPException(
                        status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.SCHEDULE_NEEDS_EVM_CHAIN
                    )
        return offered_chains

    async def raise_if_order_id_prefix_is_taken(self, new_schedule: InvoiceSchedule, *, account_id: int) -> None:
        """400 for an order id prefix a live schedule of the account uses, or whose first invoice's order id an invoice
        of the account already has (a cancelled schedule's, or one the account made itself): the runner could not bill
        that period and the first invoice would be lost."""
        if new_schedule.order_id_prefix is None:
            return
        if await self.repository.live_account_invoice_schedule_uses_prefix(
            account_id, order_id_prefix=new_schedule.order_id_prefix
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.ORDER_ID_PREFIX_USED_BY_SCHEDULE
            )
        first_order_id = self.build_order_id(
            new_schedule, period_start=self.find_next_billed_period_start(new_schedule, now=datetime.now(UTC))
        )
        if await self.invoice_service.account_order_id_is_used(first_order_id, account_id=account_id):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.ORDER_ID_PREFIX_USED_BY_INVOICE
            )

    async def list_account_invoice_schedules(
        self, account_id: int, *, page_limit: int, cursor: str | None
    ) -> SchedulePageResponse:
        """The account's schedules, newest first."""
        invoice_schedules = await self.repository.list_account_invoice_schedules_page(
            account_id,
            after=InvoiceCursorCodec().decode_cursor(cursor) if cursor else None,
            limit=page_limit + 1,
        )
        return SchedulePageResponse(
            items=[
                self.present_invoice_schedule(invoice_schedule) for invoice_schedule in invoice_schedules[:page_limit]
            ],
            next_cursor=InvoiceCursorCodec().encode_next_cursor(
                [(invoice_schedule.created_at, invoice_schedule.id) for invoice_schedule in invoice_schedules],
                page_limit=page_limit,
            ),
        )

    async def read_account_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        return self.present_invoice_schedule(
            await self.get_account_invoice_schedule(invoice_schedule_id, account_id=account_id)
        )

    async def list_invoice_schedule_invoices(
        self, invoice_schedule_id: str, *, account_id: int, page_limit: int, cursor: str | None
    ) -> InvoicePageResponse:
        invoice_schedule = await self.get_account_invoice_schedule(invoice_schedule_id, account_id=account_id)
        return await self.invoice_service.list_invoice_schedule_invoices(
            invoice_schedule.id, account_id=account_id, page_limit=page_limit, cursor=cursor
        )

    def change_status(self, invoice_schedule: InvoiceSchedule, *, status: ScheduleStatus) -> None:
        logger.info(
            "Invoice schedule status changed by its account",
            invoice_schedule_id=invoice_schedule.id,
            previous_status=invoice_schedule.status,
            status=status.value,
        )
        invoice_schedule.status = status.value

    async def lock_live_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> InvoiceSchedule:
        """The account's own schedule, locked; 400 on an ended one."""
        invoice_schedule = await self.get_account_invoice_schedule(
            invoice_schedule_id, account_id=account_id, lock=True
        )
        if (status := ScheduleStatus(invoice_schedule.status)) in ENDED_SCHEDULE_ERROR_CODES:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ENDED_SCHEDULE_ERROR_CODES[status])
        return invoice_schedule

    async def pause_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        """No invoice while paused; pausing a paused one changes nothing. 400 on an ended one."""
        invoice_schedule = await self.lock_live_invoice_schedule(invoice_schedule_id, account_id=account_id)
        if invoice_schedule.status == ScheduleStatus.ACTIVE.value:
            self.change_status(invoice_schedule, status=ScheduleStatus.PAUSED)
            invoice_schedule.paused_at = datetime.now(UTC)
            await self.repository.save_invoice_schedule(invoice_schedule)
        return self.present_invoice_schedule(invoice_schedule)

    async def resume_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        """Bills again from the first period starting now or later: a period that started while paused is skipped,
        never billed late. Resuming an active one changes nothing; 400 on an ended one."""
        invoice_schedule = await self.lock_live_invoice_schedule(invoice_schedule_id, account_id=account_id)
        if invoice_schedule.status == ScheduleStatus.ACTIVE.value:
            return self.present_invoice_schedule(invoice_schedule)
        now = datetime.now(UTC)
        invoice_schedule.paused_at = None
        invoice_schedule.last_failure_code = None
        invoice_schedule.next_period_index = max(
            invoice_schedule.next_period_index, self.find_first_period_index_from(invoice_schedule, moment=now)
        )
        if self.has_reached_its_end(invoice_schedule):
            self.change_status(invoice_schedule, status=ScheduleStatus.COMPLETED)
            invoice_schedule.ended_at = now
        else:
            self.change_status(invoice_schedule, status=ScheduleStatus.ACTIVE)
            self.wait_for_next_period(invoice_schedule)
            invoice_schedule.consecutive_failure_count = 0
        await self.repository.save_invoice_schedule(invoice_schedule)
        return self.present_invoice_schedule(invoice_schedule)

    async def cancel_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        """No more invoices, for good; those made run their course. Cancelling an ended one changes nothing."""
        invoice_schedule = await self.get_account_invoice_schedule(
            invoice_schedule_id, account_id=account_id, lock=True
        )
        if ScheduleStatus(invoice_schedule.status) not in ENDED_SCHEDULE_ERROR_CODES:
            self.change_status(invoice_schedule, status=ScheduleStatus.CANCELLED)
            invoice_schedule.ended_at = datetime.now(UTC)
            await self.repository.save_invoice_schedule(invoice_schedule)
        return self.present_invoice_schedule(invoice_schedule)

    # The watcher (runner_service.py)

    async def list_due_invoice_schedule_ids(self, *, now: datetime, limit: int) -> list[str]:
        return await self.repository.list_due_invoice_schedule_ids(now=now, limit=limit)

    async def create_due_scheduled_invoice(self, invoice_schedule_id: str, *, now: datetime) -> str | None:
        """Makes the newest started period's invoice and moves the schedule on, in your transaction. Older periods
        nobody billed are skipped, so a watcher that was down for days makes one invoice and not a pile; one that was
        down past the schedule's end date still bills the last period before it. Returns None when there was nothing to
        do or another runner has the schedule, and raises when the invoice cannot be made."""
        if (invoice_schedule := await self.repository.lock_due_invoice_schedule(invoice_schedule_id, now=now)) is None:
            return None
        if self.has_reached_its_end(invoice_schedule):
            self.complete_invoice_schedule(invoice_schedule, now=now)
            return None
        due_period_index = self.find_due_period_index(invoice_schedule, now=now)
        if due_period_index is None or due_period_index < invoice_schedule.next_period_index:
            self.wait_for_next_period(invoice_schedule)
            return None
        period_start = self.compute_period_start(invoice_schedule, period_index=due_period_index)
        skipped_period_count = due_period_index - invoice_schedule.next_period_index
        if await self.invoice_service.invoice_schedule_period_is_billed(invoice_schedule.id, period_start=period_start):
            # Billed already (the schedule's own row says otherwise only if it was moved back by hand): move on.
            invoice_schedule.next_period_index = due_period_index + 1
            self.wait_for_next_period(invoice_schedule)
            return None
        invoice = await self.invoice_service.create_invoice(
            NewInvoice(
                chain_keys=invoice_schedule.chain_keys,
                defaulted_chains=invoice_schedule.defaulted_chains,
                amount=BaseUnitConverter().parse_decimal_amount(invoice_schedule.amount),
                currency=invoice_schedule.currency,
                assets=invoice_schedule.assets,
                assets_by_chain=invoice_schedule.assets_by_chain,
                destination_address=invoice_schedule.destination_address,
                # Never None: lock_due_invoice_schedule takes only a schedule with an account.
                account_id=invoice_schedule.account_id,
                # Checked when the schedule was made; skipping the code read keeps the row lock short.
                allow_contract_destination=True,
                note=invoice_schedule.note,
                order_id=self.build_order_id(invoice_schedule, period_start=period_start),
                # The schedule's own window, never the account's per-chain one: its payer gets the link later, by
                # email or the account's server, so a checkout-length window would lapse first. The shortfall left
                # out takes the account's per-chain default.
                lifetime_seconds=invoice_schedule.lifetime_seconds or DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS,
                accuracy_percent=invoice_schedule.accuracy_percent,
                return_url=invoice_schedule.return_url,
                success_url=invoice_schedule.success_url,
                callback_url=invoice_schedule.callback_url,
                metadata=invoice_schedule.private_metadata,
                invoice_schedule_id=invoice_schedule.id,
                invoice_schedule_period_start=period_start,
            ),
            client_ip_address=None,
            creation_channel=InvoiceCreationChannel.SCHEDULE,
        )
        # A repeated order id answers the invoice made with it before instead of a new one: another period's, or one the
        # account made itself.
        if invoice.invoice_schedule_id != invoice_schedule.id or invoice.invoice_schedule_period_start != period_start:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.ORDER_ID_TAKEN)
        await self.invoice_service.record_invoice_event(invoice, event_type=InvoiceEventType.SCHEDULED_INVOICE_CREATED)
        invoice_schedule.created_invoice_count += 1
        invoice_schedule.last_invoice_created_at = now
        invoice_schedule.last_failure_code = None
        invoice_schedule.consecutive_failure_count = 0
        invoice_schedule.next_period_index = due_period_index + 1
        logger.info(
            "A schedule's period came due and its invoice was made",
            invoice_schedule_id=invoice_schedule.id,
            invoice_id=invoice.id,
            period_index=due_period_index,
            skipped_period_count=skipped_period_count,
        )
        if self.has_reached_its_end(invoice_schedule):
            self.complete_invoice_schedule(invoice_schedule, now=now)
        else:
            self.wait_for_next_period(invoice_schedule)
        await self.repository.session.flush()
        return invoice.id

    def wait_for_next_period(self, invoice_schedule: InvoiceSchedule) -> None:
        invoice_schedule.next_attempt_at = self.compute_period_start(
            invoice_schedule, period_index=invoice_schedule.next_period_index
        )

    def complete_invoice_schedule(self, invoice_schedule: InvoiceSchedule, *, now: datetime) -> None:
        invoice_schedule.status = ScheduleStatus.COMPLETED.value
        invoice_schedule.ended_at = now
        logger.info(
            "Invoice schedule reached its end",
            invoice_schedule_id=invoice_schedule.id,
            created_invoice_count=invoice_schedule.created_invoice_count,
        )

    async def record_scheduled_invoice_failure(
        self, invoice_schedule_id: str, *, failure_code: str, now: datetime
    ) -> None:
        """Notes the failure on the schedule and puts its next attempt off, longer for each failure in a row; nothing
        when the schedule is no longer active."""
        invoice_schedule = await self.repository.find_invoice_schedule(invoice_schedule_id, lock=True)
        if invoice_schedule is None or invoice_schedule.status != ScheduleStatus.ACTIVE.value:
            return
        invoice_schedule.consecutive_failure_count += 1
        invoice_schedule.last_failure_code = failure_code
        invoice_schedule.last_failure_at = now
        retry_in_seconds = RETRY_IN_SECONDS_BY_FAILURES[
            min(invoice_schedule.consecutive_failure_count, len(RETRY_IN_SECONDS_BY_FAILURES)) - 1
        ]
        invoice_schedule.next_attempt_at = now + timedelta(seconds=retry_in_seconds)
        await self.repository.session.flush()
        logger.warning(
            "A schedule's due invoice could not be made; retried later",
            invoice_schedule_id=invoice_schedule.id,
            period_index=invoice_schedule.next_period_index,
            failure_code=failure_code,
            consecutive_failure_count=invoice_schedule.consecutive_failure_count,
            retry_in_seconds=retry_in_seconds,
        )
