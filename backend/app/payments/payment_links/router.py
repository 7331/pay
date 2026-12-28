"""Quantity link routes, thin: the account's links under the passkey session cookie or its API token, and the payer's
public, rate-limited routes."""

from typing import Annotated

from fastapi import APIRouter, Path, Response

from app.lifespan.dependencies import ClientIPAddressDependency
from app.payments.accounts.dependencies import (
    AccountOrAPITokenAccessDependency,
    AccountPreferencesServiceDependency,
)
from app.payments.accounts.enums import AccountErrorCode
from app.payments.accounts.models import AccountAccess, AccountAPITokenAccess
from app.payments.chains.enums import ChainErrorCode
from app.payments.invoices.enums import InvoiceErrorCode
from app.payments.invoices.models import InvoicePageResponse, InvoicePublicResponse
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.payments.payment_links.dependencies import PaymentLinkServiceDependency
from app.payments.payment_links.enums import PaymentLinkErrorCode
from app.payments.payment_links.models import (
    CreatePaymentLinkInvoiceRequest,
    CreatePaymentLinkRequest,
    PaymentLinkAccountResponse,
    PaymentLinkPageResponse,
    PaymentLinkPublicResponse,
)
from app.shared.enums import RequestErrorCode
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX, DEFAULT_PAGE_LIMIT, PageCursor, PageLimit

payment_links_router = APIRouter(prefix=API_PREFIX, tags=["payment links"])

# `lnk_` and 22 base58 characters (app/shared/identifiers.py).
PaymentLinkIDPath = Annotated[str, Path(pattern=r"^lnk_[1-9A-HJ-NP-Za-km-z]{22}$")]
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
PAYMENT_LINK_READ_ERRORS = (RequestErrorCode.VALIDATION_ERROR, PaymentLinkErrorCode.PAYMENT_LINK_NOT_FOUND)


@payment_links_router.post(
    "/payment-links",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        RequestErrorCode.AMOUNT_INVALID,
        RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS,
        InvoiceErrorCode.AMOUNT_BELOW_MINIMUM,
        InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM,
        ChainErrorCode.NO_ASSET_PICKED,
        InvoiceErrorCode.MONERO_WITH_OTHER_CHAINS,
        InvoiceErrorCode.DESTINATION_REQUIRED,
        InvoiceErrorCode.DESTINATION_IS_CONTRACT,
        InvoiceErrorCode.DESTINATION_IS_DEPOSIT_ADDRESS,
        InvoiceErrorCode.DESTINATION_NOT_PAYABLE,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        AccountErrorCode.ORIGIN_MISMATCH,
        MoneroWalletErrorCode.MONERO_WALLET_MISSING,
        ChainErrorCode.FACTORY_NOT_DEPLOYED,
        RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE,
        RequestErrorCode.SERVICE_UNAVAILABLE,
    ),
)
async def create_payment_link(
    link_request: CreatePaymentLinkRequest,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    payment_link_service: PaymentLinkServiceDependency,
    account_preferences_service: AccountPreferencesServiceDependency,
) -> PaymentLinkAccountResponse:
    """The account's quantity link, by session or API token. Made in the browser, each offered chain's coins become
    the account's starting coins there, as a fiat invoice's do; a server's links change no setting."""
    payment_link, offered_assets_by_chain = await payment_link_service.create_payment_link(
        link_request, account_access=account_access
    )
    match account_access:
        case AccountAccess():
            await account_preferences_service.save_accepted_asset_symbols(
                account_access, accepted_asset_symbols_by_chain=offered_assets_by_chain
            )
        case AccountAPITokenAccess():
            pass
    return payment_link


@payment_links_router.get(
    "/payment-links",
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, RequestErrorCode.CURSOR_INVALID
    ),
)
async def list_payment_links(
    *,
    account_access: AccountOrAPITokenAccessDependency,
    payment_link_service: PaymentLinkServiceDependency,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> PaymentLinkPageResponse:
    """Newest first, by session or API token."""
    return await payment_link_service.list_account_payment_links(
        account_access.account_id, page_limit=limit, cursor=cursor
    )


@payment_links_router.get(
    "/payment-links/{payment_link_id}",
    responses=ErrorResponseDescriber().describe_error_responses(*PAYMENT_LINK_READ_ERRORS),
)
async def read_payment_link(
    payment_link_id: PaymentLinkIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    payment_link_service: PaymentLinkServiceDependency,
) -> PaymentLinkAccountResponse:
    """By session or API token; another account's link is 404."""
    return await payment_link_service.read_account_payment_link(payment_link_id, account_id=account_access.account_id)


@payment_links_router.get(
    "/payment-links/{payment_link_id}/invoices",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PAYMENT_LINK_READ_ERRORS, RequestErrorCode.CURSOR_INVALID
    ),
)
async def list_payment_link_invoices(
    payment_link_id: PaymentLinkIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    payment_link_service: PaymentLinkServiceDependency,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> InvoicePageResponse:
    """The invoices payers made from the link, newest first."""
    return await payment_link_service.list_payment_link_invoices(
        payment_link_id, account_id=account_access.account_id, page_limit=limit, cursor=cursor
    )


@payment_links_router.post(
    "/payment-links/{payment_link_id}/close",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PAYMENT_LINK_READ_ERRORS, AccountErrorCode.ORIGIN_MISMATCH
    ),
)
async def close_payment_link(
    payment_link_id: PaymentLinkIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    payment_link_service: PaymentLinkServiceDependency,
) -> PaymentLinkAccountResponse:
    """No new payer after this; invoices already made run their course."""
    return await payment_link_service.close_payment_link(payment_link_id, account_id=account_access.account_id)


@payment_links_router.get(
    "/public/payment-links/{payment_link_id}",
    responses=ErrorResponseDescriber().describe_error_responses(*PAYMENT_LINK_READ_ERRORS),
)
async def read_public_payment_link(
    payment_link_id: PaymentLinkIDPath, *, response: Response, payment_link_service: PaymentLinkServiceDependency
) -> PaymentLinkPublicResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await payment_link_service.read_public_payment_link(payment_link_id)


@payment_links_router.post(
    "/public/payment-links/{payment_link_id}/invoices",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        *PAYMENT_LINK_READ_ERRORS,
        RequestErrorCode.TOO_MANY_OPEN_INVOICES,
        RequestErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED,
        PaymentLinkErrorCode.SOLD_OUT,
        PaymentLinkErrorCode.PAYMENT_LINK_CLOSED,
        InvoiceErrorCode.CHAIN_REQUIRED,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
        InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM,
        MoneroWalletErrorCode.MONERO_WALLET_MISSING,
        MoneroWalletErrorCode.MONERO_WALLET_CHANGE_CONFLICT,
        MoneroWalletErrorCode.MONERO_LOOKAHEAD_EXHAUSTED,
        ChainErrorCode.FACTORY_NOT_DEPLOYED,
        RequestErrorCode.PRICE_UNAVAILABLE,
        RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE,
        RequestErrorCode.SERVICE_UNAVAILABLE,
    ),
)
async def create_payment_link_invoice(
    payment_link_id: PaymentLinkIDPath,
    *,
    invoice_request: CreatePaymentLinkInvoiceRequest,
    client_ip_address: ClientIPAddressDependency,
    payment_link_service: PaymentLinkServiceDependency,
) -> InvoicePublicResponse:
    """The payer's own invoice in the picked coin on the picked chain, its quote live at once: takes a slot."""
    return await payment_link_service.create_payment_link_invoice(
        payment_link_id,
        chain_key=invoice_request.chain_id,
        asset_symbol=invoice_request.asset_symbol,
        client_ip_address=client_ip_address,
    )
