"""Deposit address routes, thin: every one by the account's session or its API token, scoped to the account."""

from typing import Annotated

from fastapi import APIRouter, Path, Query, Response

from app.lifespan.dependencies import ResourcesDependency
from app.payments.accounts.dependencies import AccountOrApiTokenAccessDependency
from app.payments.static_deposit_addresses.dependencies import StaticDepositAddressServiceDependency
from app.payments.static_deposit_addresses.models import (
    CUSTOMER_REFERENCE_MAXIMUM_LENGTH,
    CreateDepositAddressRequest,
    DepositAddressPageResponse,
    DepositAddressResponse,
)
from app.shared.enums import ApiErrorCode
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX, DEFAULT_PAGE_LIMIT, PageCursor, PageLimit

static_deposit_addresses_router = APIRouter(prefix=API_PREFIX, tags=["deposit addresses"])

NO_STORE_HEADERS = {"Cache-Control": "no-store"}
# Public ids: ``sda_`` and 22 base58 characters (app/shared/identifiers.py).
DepositAddressIdPath = Annotated[str, Path(pattern=r"^sda_[1-9A-HJ-NP-Za-km-z]{22}$")]


@static_deposit_addresses_router.post(
    "/deposit-addresses",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        ApiErrorCode.VALIDATION_ERROR,
        ApiErrorCode.DESTINATION_REFUSED,
        ApiErrorCode.CHAIN_NOT_ENABLED,
        ApiErrorCode.ASSET_NOT_SUPPORTED,
        ApiErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        ApiErrorCode.ORIGIN_MISMATCH,
        ApiErrorCode.DEPOSIT_ADDRESS_LIMIT_REACHED,
        ApiErrorCode.FACTORY_NOT_DEPLOYED,
        ApiErrorCode.SERVICE_UNAVAILABLE,
    ),
)
async def create_deposit_address(
    creation_request: CreateDepositAddressRequest,
    *,
    account_access: AccountOrApiTokenAccessDependency,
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
        ApiErrorCode.VALIDATION_ERROR, ApiErrorCode.CHAIN_NOT_ENABLED
    ),
)
async def list_deposit_addresses(
    *,
    response: Response,
    account_access: AccountOrApiTokenAccessDependency,
    static_deposit_address_service: StaticDepositAddressServiceDependency,
    chain_id: str | None = Query(default=None, max_length=32),
    customer_reference: str | None = Query(default=None, min_length=1, max_length=CUSTOMER_REFERENCE_MAXIMUM_LENGTH),
    customer_reference_prefix: str | None = Query(
        default=None, min_length=1, max_length=CUSTOMER_REFERENCE_MAXIMUM_LENGTH
    ),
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
        ApiErrorCode.VALIDATION_ERROR, ApiErrorCode.DEPOSIT_ADDRESS_NOT_FOUND
    ),
)
async def read_deposit_address(
    deposit_address_id: DepositAddressIdPath,
    *,
    response: Response,
    account_access: AccountOrApiTokenAccessDependency,
    static_deposit_address_service: StaticDepositAddressServiceDependency,
) -> DepositAddressResponse:
    """With its newest 100 payments; another account's is 404."""
    response.headers.update(NO_STORE_HEADERS)
    return await static_deposit_address_service.read_static_deposit_address(
        deposit_address_id, account_id=account_access.account_id
    )
