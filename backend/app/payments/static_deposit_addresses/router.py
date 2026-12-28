"""Deposit address routes, thin: every one by the account's session or its API token, scoped to the account."""

from typing import Annotated

from fastapi import APIRouter, Path, Query, Response

from app.lifespan.dependencies import ResourcesDependency
from app.payments.accounts.dependencies import AccountOrAPITokenAccessDependency
from app.payments.accounts.enums import AccountErrorCode
from app.payments.chains.enums import ChainErrorCode
from app.payments.invoices.enums import InvoiceErrorCode
from app.payments.static_deposit_addresses.dependencies import StaticDepositAddressServiceDependency
from app.payments.static_deposit_addresses.enums import StaticDepositAddressErrorCode
from app.payments.static_deposit_addresses.models import (
    CUSTOMER_REFERENCE_PATTERN,
    CreateDepositAddressRequest,
    DepositAddressPageResponse,
    DepositAddressResponse,
)
from app.shared.enums import RequestErrorCode
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX, DEFAULT_PAGE_LIMIT, PageCursor, PageLimit

static_deposit_addresses_router = APIRouter(prefix=API_PREFIX, tags=["deposit addresses"])

NO_STORE_HEADERS = {"Cache-Control": "no-store"}
# Public ids: ``sda_`` and 22 base58 characters (app/shared/identifiers.py).
DepositAddressIDPath = Annotated[str, Path(pattern=r"^sda_[1-9A-HJ-NP-Za-km-z]{22}$")]


@static_deposit_addresses_router.post(
    "/deposit-addresses",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.DESTINATION_REQUIRED,
        InvoiceErrorCode.DESTINATION_IS_CONTRACT,
        InvoiceErrorCode.DESTINATION_IS_DEPOSIT_ADDRESS,
        InvoiceErrorCode.DESTINATION_NOT_PAYABLE,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        AccountErrorCode.ORIGIN_MISMATCH,
        StaticDepositAddressErrorCode.DEPOSIT_ADDRESS_LIMIT_REACHED,
        ChainErrorCode.FACTORY_NOT_DEPLOYED,
        RequestErrorCode.SERVICE_UNAVAILABLE,
    ),
)
async def create_deposit_address(
    creation_request: CreateDepositAddressRequest,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    static_deposit_address_service: StaticDepositAddressServiceDependency,
    resources: ResourcesDependency,
) -> DepositAddressResponse:
    """The account's permanent address for the customer on the network; repeating it answers the one already made."""
    return await static_deposit_address_service.create_static_deposit_address(
        creation_request,
        account_access=account_access,
        maximum_addresses=resources.maximum_static_deposit_addresses_per_account,
    )


@static_deposit_addresses_router.get(
    "/deposit-addresses",
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        RequestErrorCode.CONFLICTING_FIELDS,
        RequestErrorCode.CURSOR_INVALID,
        ChainErrorCode.CHAIN_NOT_ENABLED,
    ),
)
async def list_deposit_addresses(
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    static_deposit_address_service: StaticDepositAddressServiceDependency,
    chain_id: str | None = Query(default=None, max_length=32),
    customer_reference: str | None = Query(default=None, pattern=CUSTOMER_REFERENCE_PATTERN),
    customer_reference_prefix: str | None = Query(default=None, pattern=CUSTOMER_REFERENCE_PATTERN),
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> DepositAddressPageResponse:
    """Newest first; ``customer_reference`` gives 0 or 1 per network, ``customer_reference_prefix`` those
    starting with it; not both."""
    response.headers.update(NO_STORE_HEADERS)
    return await static_deposit_address_service.list_static_deposit_addresses(
        account_access.account_id,
        chain_key=chain_id,
        customer_reference=customer_reference,
        customer_reference_prefix=customer_reference_prefix,
        page_limit=limit,
        cursor=cursor,
    )


@static_deposit_addresses_router.get(
    "/deposit-addresses/{deposit_address_id}",
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, StaticDepositAddressErrorCode.DEPOSIT_ADDRESS_NOT_FOUND
    ),
)
async def read_deposit_address(
    deposit_address_id: DepositAddressIDPath,
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    static_deposit_address_service: StaticDepositAddressServiceDependency,
) -> DepositAddressResponse:
    """With its newest 100 payments; another account's is 404."""
    response.headers.update(NO_STORE_HEADERS)
    return await static_deposit_address_service.read_static_deposit_address(
        deposit_address_id, account_id=account_access.account_id
    )
