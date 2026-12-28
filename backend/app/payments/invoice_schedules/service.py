"""An account's invoice schedules (PLAN.md section 18). The watcher locks the schedule, then the account's invoice
creation, and makes the invoice and moves the schedule on in one transaction, so a period is billed at most once.
Nothing is pulled from the payer: the account's own server sends them the link."""

from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.payments.accounts.models import AccountAccess, AccountAPITokenAccess
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoice_schedules.enums import InvoiceScheduleErrorCode, ScheduleStatus
from app.payments.invoice_schedules.models import (
    DEFAULT_SCHEDULED_INVOICE_LIFETIME_SECONDS,
    CreateScheduleRequest,
    SchedulePageResponse,
    ScheduleResponse,
)
from app.payments.invoice_schedules.periods import InvoiceSchedulePeriodCalendar
from app.payments.invoice_schedules.repository import InvoiceScheduleRepository
from app.payments.invoice_schedules.schedule_facts_service import InvoiceScheduleFactsService
from app.payments.invoice_schedules.schedule_presenter import InvoiceSchedulePresenter
from app.payments.invoice_schedules.schedule_request_checker import InvoiceScheduleRequestChecker
from app.payments.invoice_schedules.tables import InvoiceSchedule
from app.payments.invoices.account_invoice_offer_resolver import AccountInvoiceOfferResolver
from app.payments.invoices.enums import InvoiceCreationChannel, InvoiceEventType
from app.payments.invoices.invoice_cursor_codec import InvoiceCursorCodec
from app.payments.invoices.models import InvoicePageResponse, NewInvoice
from app.payments.invoices.offered_chains import FIAT_CURRENCIES, OfferedChainsResolver
from app.payments.invoices.service import InvoiceService
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.identifiers import PublicIDGenerator

logger = structlog.get_logger(__name__)

ENDED_SCHEDULE_ERROR_CODES = {
    ScheduleStatus.CANCELLED: InvoiceScheduleErrorCode.SCHEDULE_CANCELLED,
    ScheduleStatus.COMPLETED: InvoiceScheduleErrorCode.SCHEDULE_COMPLETED,
}


class InvoiceScheduleService:
    """An account's invoice schedules and the watcher's billing of their due periods, on one session."""

    def __init__(self, session: AsyncSession, *, invoice_service: InvoiceService) -> None:
        self.repository = InvoiceScheduleRepository(session=session)
        self.invoice_service = invoice_service
        self.chains_service = invoice_service.chains_service
        self.period_calendar = InvoiceSchedulePeriodCalendar()
        self.schedule_facts_service = InvoiceScheduleFactsService()
        self.schedule_presenter = InvoiceSchedulePresenter(self.chains_service)
        self.schedule_request_checker = InvoiceScheduleRequestChecker()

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
    ) -> tuple[ScheduleResponse, dict[str, list[str]]]:
        """Makes the schedule after the checks its first invoice would get, except the price, which each invoice quotes
        when it is due. Every offered chain must answer now, since the runner does not check the destination again.
        Returns the schedule and each offered chain's coins."""
        account_id = account_access.account_id
        currency = schedule_request.price.currency.upper()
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
        amount = BaseUnitConverter().parse_decimal_amount(schedule_request.price.amount)
        self.schedule_request_checker.raise_if_schedule_amount_is_invalid(amount, currency=currency, offered=offered)
        if currency not in FIAT_CURRENCIES:
            # The one coin offered, as its network spells it (``USDC.e``), like the schedule's invoices.
            currency = offered[offered_chains[0].key][0].symbol
        starts_at, ends_at = self.schedule_request_checker.resolve_schedule_window(schedule_request)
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
        await self.raise_if_order_id_prefix_is_taken(schedule_request, account_id=account_id, starts_at=starts_at)
        invoice_schedule = await self.repository.insert_invoice_schedule(
            InvoiceSchedule(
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
        )
        logger.info(
            "Invoice schedule created",
            invoice_schedule_id=invoice_schedule.id,
            interval=schedule_request.interval.value,
        )
        offered_asset_symbols_by_chain = {
            chain_key: [asset.symbol for asset in chain_assets] for chain_key, chain_assets in offered.items()
        }
        return self.schedule_presenter.present_invoice_schedule(invoice_schedule), offered_asset_symbols_by_chain

    def list_schedule_offered_evm_chains(self, offered_chain_keys: list[str]) -> list[EVMChainConfiguration]:
        """Each offered chain, refused unless it is an EVM chain with a deposit factory configured."""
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

    async def raise_if_order_id_prefix_is_taken(
        self, schedule_request: CreateScheduleRequest, *, account_id: int, starts_at: datetime
    ) -> None:
        """Refuses an order id prefix a live schedule of the account uses, or whose first invoice's order id an invoice
        of the account already has (400 ``order_id_prefix_used_by_invoice`` or ``order_id_prefix_used_by_schedule``)."""
        if schedule_request.order_id_prefix is not None and (
            await self.repository.live_account_invoice_schedule_uses_prefix(
                account_id, order_id_prefix=schedule_request.order_id_prefix
            )
        ):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.ORDER_ID_PREFIX_USED_BY_SCHEDULE
            )
        if schedule_request.order_id_prefix is not None:
            # A cancelled schedule's (or the account's own) invoice may already hold the first period's order id; the
            # runner would refuse that period as order_id_taken and the first invoice would be lost.
            first_period_index = (
                self.period_calendar.find_latest_started_period_index(
                    starts_at, interval=schedule_request.interval, now=datetime.now(UTC)
                )
                or 0
            )
            first_period_start = self.period_calendar.compute_period_start(
                starts_at, interval=schedule_request.interval, period_index=first_period_index
            )
            first_order_id = (
                f"{schedule_request.order_id_prefix}-{self.period_calendar.format_period_day(first_period_start)}"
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
                self.schedule_presenter.present_invoice_schedule(invoice_schedule)
                for invoice_schedule in invoice_schedules[:page_limit]
            ],
            next_cursor=InvoiceCursorCodec().encode_next_cursor(
                [(invoice_schedule.created_at, invoice_schedule.id) for invoice_schedule in invoice_schedules],
                page_limit=page_limit,
            ),
        )

    async def read_account_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        return self.schedule_presenter.present_invoice_schedule(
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

    async def pause_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        """No invoice while paused; pausing a paused one changes nothing. 400 on an ended one."""
        invoice_schedule = await self.get_account_invoice_schedule(
            invoice_schedule_id, account_id=account_id, lock=True
        )
        status = ScheduleStatus(invoice_schedule.status)
        if status is ScheduleStatus.ACTIVE:
            self.change_status(invoice_schedule, status=ScheduleStatus.PAUSED)
            invoice_schedule.paused_at = datetime.now(UTC)
            await self.repository.save_invoice_schedule(invoice_schedule)
        elif status is not ScheduleStatus.PAUSED:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ENDED_SCHEDULE_ERROR_CODES[status])
        return self.schedule_presenter.present_invoice_schedule(invoice_schedule)

    async def resume_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        """Bills again from the first period starting now or later: a period that started while paused is skipped,
        never billed late. Resuming an active one changes nothing; 400 on an ended one."""
        invoice_schedule = await self.get_account_invoice_schedule(
            invoice_schedule_id, account_id=account_id, lock=True
        )
        status = ScheduleStatus(invoice_schedule.status)
        if status is ScheduleStatus.ACTIVE:
            return self.schedule_presenter.present_invoice_schedule(invoice_schedule)
        if status is not ScheduleStatus.PAUSED:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=ENDED_SCHEDULE_ERROR_CODES[status])
        now = datetime.now(UTC)
        next_period_index = max(
            invoice_schedule.next_period_index,
            self.period_calendar.find_first_period_index_from(
                invoice_schedule.starts_at,
                interval=self.schedule_facts_service.get_interval(invoice_schedule),
                moment=now,
            ),
        )
        invoice_schedule.paused_at = None
        invoice_schedule.last_failure_code = None
        invoice_schedule.next_period_index = next_period_index
        if self.schedule_facts_service.has_reached_its_end(invoice_schedule, next_period_index=next_period_index):
            self.change_status(invoice_schedule, status=ScheduleStatus.COMPLETED)
            invoice_schedule.ended_at = now
        else:
            self.change_status(invoice_schedule, status=ScheduleStatus.ACTIVE)
            invoice_schedule.next_attempt_at = self.schedule_facts_service.compute_period_start(
                invoice_schedule, period_index=next_period_index
            )
            invoice_schedule.consecutive_failure_count = 0
        await self.repository.save_invoice_schedule(invoice_schedule)
        return self.schedule_presenter.present_invoice_schedule(invoice_schedule)

    async def cancel_invoice_schedule(self, invoice_schedule_id: str, *, account_id: int) -> ScheduleResponse:
        """No more invoices, for good; those made run their course. Cancelling an ended one changes nothing."""
        invoice_schedule = await self.get_account_invoice_schedule(
            invoice_schedule_id, account_id=account_id, lock=True
        )
        if not self.schedule_facts_service.is_ended(ScheduleStatus(invoice_schedule.status)):
            self.change_status(invoice_schedule, status=ScheduleStatus.CANCELLED)
            invoice_schedule.ended_at = datetime.now(UTC)
            await self.repository.save_invoice_schedule(invoice_schedule)
        return self.schedule_presenter.present_invoice_schedule(invoice_schedule)

    # The watcher (runner_service.py)

    async def list_due_invoice_schedule_ids(self, *, now: datetime, limit: int) -> list[str]:
        return await self.repository.list_due_invoice_schedule_ids(now=now, limit=limit)

    async def create_due_scheduled_invoice(self, invoice_schedule_id: str, *, now: datetime) -> str | None:
        """Makes the newest started period's invoice and moves the schedule on, in your transaction. Older periods
        nobody billed are skipped, so a watcher that was down for days makes one invoice and not a pile. Returns None
        when there was nothing to do or another runner has the schedule, and raises when the invoice cannot be made."""
        invoice_schedule = await self.repository.lock_due_invoice_schedule(invoice_schedule_id, now=now)
        if invoice_schedule is None:
            return None
        latest_started = self.period_calendar.find_latest_started_period_index(
            invoice_schedule.starts_at, interval=self.schedule_facts_service.get_interval(invoice_schedule), now=now
        )
        if latest_started is None or latest_started < invoice_schedule.next_period_index:
            invoice_schedule.next_attempt_at = self.schedule_facts_service.compute_period_start(
                invoice_schedule, period_index=invoice_schedule.next_period_index
            )
            return None
        if self.schedule_facts_service.has_reached_its_end(invoice_schedule, next_period_index=latest_started):
            self.complete_invoice_schedule(invoice_schedule, now=now)
            return None
        period_start = self.schedule_facts_service.compute_period_start(invoice_schedule, period_index=latest_started)
        if await self.invoice_service.invoice_schedule_period_is_billed(invoice_schedule.id, period_start=period_start):
            # Billed already (the schedule's own row says otherwise only if it was moved back by hand): move on.
            invoice_schedule.next_period_index = latest_started + 1
            invoice_schedule.next_attempt_at = self.schedule_facts_service.compute_period_start(
                invoice_schedule, period_index=latest_started + 1
            )
            return None
        order_id_prefix = self.schedule_facts_service.get_order_id_prefix(invoice_schedule)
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
                order_id=f"{order_id_prefix}-{self.period_calendar.format_period_day(period_start)}",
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
        # A repeated order id answers the invoice made with it before instead of a new one.
        if invoice.invoice_schedule_id != invoice_schedule.id:
            # One the account made itself.
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.ORDER_ID_TAKEN)
        if invoice.invoice_schedule_period_start != period_start:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceScheduleErrorCode.ORDER_ID_TAKEN)
        await self.invoice_service.record_invoice_event(invoice, event_type=InvoiceEventType.SCHEDULED_INVOICE_CREATED)
        invoice_schedule.created_invoice_count += 1
        invoice_schedule.last_invoice_created_at = now
        invoice_schedule.last_failure_code = None
        invoice_schedule.consecutive_failure_count = 0
        skipped_period_count = latest_started - invoice_schedule.next_period_index
        invoice_schedule.next_period_index = latest_started + 1
        logger.info(
            "A schedule's period came due and its invoice was made",
            invoice_schedule_id=invoice_schedule.id,
            invoice_id=invoice.id,
            period_index=latest_started,
            skipped_period_count=skipped_period_count,
        )
        if self.schedule_facts_service.has_reached_its_end(invoice_schedule, next_period_index=latest_started + 1):
            self.complete_invoice_schedule(invoice_schedule, now=now)
        else:
            invoice_schedule.next_attempt_at = self.schedule_facts_service.compute_period_start(
                invoice_schedule, period_index=latest_started + 1
            )
        await self.repository.session.flush()
        return invoice.id

    def complete_invoice_schedule(self, invoice_schedule: InvoiceSchedule, *, now: datetime) -> None:
        invoice_schedule.status = ScheduleStatus.COMPLETED.value
        invoice_schedule.ended_at = now
        logger.info(
            "Invoice schedule reached its end",
            invoice_schedule_id=invoice_schedule.id,
            created_invoice_count=invoice_schedule.created_invoice_count,
        )

    async def record_scheduled_invoice_failure(
        self, invoice_schedule_id: str, *, failure_code: str, now: datetime, retry_in_seconds_by_failures: list[int]
    ) -> tuple[int, int, int] | None:
        """Notes the refusal on the schedule and puts its next attempt off, longer for each failure in a row (the
        last step repeats); answers (period index, failures in a row, seconds until the retry), or None when the
        schedule is no longer active."""
        invoice_schedule = await self.repository.find_invoice_schedule(invoice_schedule_id, lock=True)
        if invoice_schedule is None or invoice_schedule.status != ScheduleStatus.ACTIVE.value:
            return None
        invoice_schedule.consecutive_failure_count += 1
        invoice_schedule.last_failure_code = failure_code
        invoice_schedule.last_failure_at = now
        retry_in_seconds = retry_in_seconds_by_failures[
            min(invoice_schedule.consecutive_failure_count, len(retry_in_seconds_by_failures)) - 1
        ]
        invoice_schedule.next_attempt_at = datetime.fromtimestamp(now.timestamp() + retry_in_seconds, tz=UTC)
        await self.repository.session.flush()
        return invoice_schedule.next_period_index, invoice_schedule.consecutive_failure_count, retry_in_seconds
