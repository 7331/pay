"""Schedule routes, thin: the account's schedules under the passkey session cookie or its API token, like its
invoices and quantity links."""

from typing import Annotated

from fastapi import APIRouter, Path, Response

from app.lifespan.dependencies import ResourcesDependency
from app.payments.accounts.dependencies import AccountOrAPITokenAccessDependency, AccountPreferencesServiceDependency
from app.payments.accounts.enums import AccountErrorCode
from app.payments.accounts.models import AccountAccess
from app.payments.chains.enums import ChainErrorCode
from app.payments.invoice_schedules.dependencies import InvoiceScheduleServiceDependency
from app.payments.invoice_schedules.enums import InvoiceScheduleErrorCode
from app.payments.invoice_schedules.models import (
    CreateScheduleRequest,
    SchedulePageResponse,
    ScheduleResponse,
)
from app.payments.invoices.enums import InvoiceErrorCode
from app.payments.invoices.models import InvoicePageResponse
from app.payments.invoices.offered_chains import FIAT_CURRENCIES
from app.shared.enums import RequestErrorCode
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX, DEFAULT_PAGE_LIMIT, PageCursor, PageLimit

invoice_schedules_router = APIRouter(prefix=API_PREFIX, tags=["schedules"])

# `sch_` and 22 base58 characters (app/shared/identifiers.py).
ScheduleIDPath = Annotated[str, Path(pattern=r"^sch_[1-9A-HJ-NP-Za-km-z]{22}$")]
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
SCHEDULE_READ_ERRORS = (RequestErrorCode.VALIDATION_ERROR, InvoiceScheduleErrorCode.SCHEDULE_NOT_FOUND)
SCHEDULE_CHANGE_ERROR_RESPONSES = ErrorResponseDescriber().describe_error_responses(
    *SCHEDULE_READ_ERRORS,
    AccountErrorCode.ORIGIN_MISMATCH,
    InvoiceScheduleErrorCode.SCHEDULE_CANCELLED,
    InvoiceScheduleErrorCode.SCHEDULE_COMPLETED,
)


@invoice_schedules_router.post(
    "/schedules",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        RequestErrorCode.AMOUNT_INVALID,
        RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS,
        InvoiceErrorCode.AMOUNT_BELOW_MINIMUM,
        InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM,
        InvoiceErrorCode.CRYPTO_PRICE_NEEDS_ONE_ASSET,
        InvoiceErrorCode.MONERO_WITH_OTHER_CHAINS,
        ChainErrorCode.NO_ASSET_PICKED,
        RequestErrorCode.CONFLICTING_FIELDS,
        RequestErrorCode.TIME_RANGE_INVALID,
        RequestErrorCode.CALLBACK_URL_NEEDS_WEBHOOK,
        RequestErrorCode.WEBHOOK_URL_INVALID,
        RequestErrorCode.WEBHOOK_URL_NOT_PUBLIC,
        InvoiceErrorCode.DESTINATION_REQUIRED,
        InvoiceErrorCode.DESTINATION_IS_CONTRACT,
        InvoiceErrorCode.DESTINATION_IS_DEPOSIT_ADDRESS,
        InvoiceErrorCode.DESTINATION_NOT_PAYABLE,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        InvoiceScheduleErrorCode.SCHEDULE_NEEDS_EVM_CHAIN,
        AccountErrorCode.ORIGIN_MISMATCH,
        InvoiceScheduleErrorCode.TOO_MANY_SCHEDULES,
        InvoiceScheduleErrorCode.ORDER_ID_PREFIX_USED_BY_INVOICE,
        InvoiceScheduleErrorCode.ORDER_ID_PREFIX_USED_BY_SCHEDULE,
        ChainErrorCode.FACTORY_NOT_DEPLOYED,
        RequestErrorCode.SERVICE_UNAVAILABLE,
    ),
)
async def create_schedule(
    schedule_request: CreateScheduleRequest,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
    account_preferences_service: AccountPreferencesServiceDependency,
    resources: ResourcesDependency,
) -> ScheduleResponse:
    """The account's schedule, by session or API token. Made in the browser at a fiat amount, each offered chain's
    coins become the account's starting coins there, as a fiat invoice's do; a server's schedules change no setting."""
    schedule, offered_asset_symbols_by_chain = await invoice_schedule_service.create_invoice_schedule(
        schedule_request,
        account_access=account_access,
        maximum_schedules=resources.maximum_invoice_schedules_per_account,
    )
    match account_access:
        case AccountAccess() if schedule.price.currency in FIAT_CURRENCIES:
            await account_preferences_service.save_accepted_asset_symbols(
                account_access, accepted_asset_symbols_by_chain=offered_asset_symbols_by_chain
            )
        case _:
            pass
    return schedule


@invoice_schedules_router.get(
    "/schedules",
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, RequestErrorCode.CURSOR_INVALID
    ),
)
async def list_schedules(
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> SchedulePageResponse:
    """Newest first, by session or API token."""
    response.headers.update(NO_STORE_HEADERS)
    return await invoice_schedule_service.list_account_invoice_schedules(
        account_access.account_id, page_limit=limit, cursor=cursor
    )


@invoice_schedules_router.get(
    "/schedules/{schedule_id}",
    responses=ErrorResponseDescriber().describe_error_responses(*SCHEDULE_READ_ERRORS),
)
async def read_schedule(
    schedule_id: ScheduleIDPath,
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
) -> ScheduleResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await invoice_schedule_service.read_account_invoice_schedule(
        schedule_id, account_id=account_access.account_id
    )


@invoice_schedules_router.get(
    "/schedules/{schedule_id}/invoices",
    responses=ErrorResponseDescriber().describe_error_responses(*SCHEDULE_READ_ERRORS, RequestErrorCode.CURSOR_INVALID),
)
async def list_schedule_invoices(
    schedule_id: ScheduleIDPath,
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> InvoicePageResponse:
    """The schedule's invoices, newest period first."""
    response.headers.update(NO_STORE_HEADERS)
    return await invoice_schedule_service.list_invoice_schedule_invoices(
        schedule_id, account_id=account_access.account_id, page_limit=limit, cursor=cursor
    )


@invoice_schedules_router.post("/schedules/{schedule_id}/pause", responses=SCHEDULE_CHANGE_ERROR_RESPONSES)
async def pause_schedule(
    schedule_id: ScheduleIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
) -> ScheduleResponse:
    """Stops making invoices; a period that starts while paused is never billed."""
    return await invoice_schedule_service.pause_invoice_schedule(schedule_id, account_id=account_access.account_id)


@invoice_schedules_router.post("/schedules/{schedule_id}/resume", responses=SCHEDULE_CHANGE_ERROR_RESPONSES)
async def resume_schedule(
    schedule_id: ScheduleIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
) -> ScheduleResponse:
    """Bills again from the next period still to come, not one missed while paused."""
    return await invoice_schedule_service.resume_invoice_schedule(schedule_id, account_id=account_access.account_id)


@invoice_schedules_router.post("/schedules/{schedule_id}/cancel", responses=SCHEDULE_CHANGE_ERROR_RESPONSES)
async def cancel_schedule(
    schedule_id: ScheduleIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_schedule_service: InvoiceScheduleServiceDependency,
) -> ScheduleResponse:
    """Ends the schedule; invoices already made run their course."""
    return await invoice_schedule_service.cancel_invoice_schedule(schedule_id, account_id=account_access.account_id)
