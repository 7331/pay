"""Invoice routes, thin: anyone's one-tap invoice, the signed-in account's own invoices under the passkey session
cookie or its API token, and the payer's public, rate-limited routes. Refunds stay session only: they pay from the
operator float."""

from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import APIRouter, HTTPException, Query, Response

from app.lifespan.dependencies import ClientIPAddressDependency
from app.payments.accounts.dependencies import (
    AccountAccessDependency,
    AccountOrAPITokenAccessDependency,
    AccountPreferencesServiceDependency,
    OptionalAccountAccessDependency,
)
from app.payments.accounts.enums import AccountErrorCode
from app.payments.accounts.models import AccountAccess, AccountAPITokenAccess
from app.payments.chains.enums import ChainErrorCode
from app.payments.invoices.account_invoice_offer_resolver import AccountInvoiceOfferResolver
from app.payments.invoices.csv_streaming_response import CSVStreamingResponse
from app.payments.invoices.dependencies import (
    InvoiceExportServiceDependency,
    InvoiceServiceDependency,
    PaymentChecksServiceDependency,
)
from app.payments.invoices.enums import InvoiceCreationChannel, InvoiceErrorCode, InvoiceStatus, QRKind
from app.payments.invoices.models import (
    AccountRefundRequest,
    ChoosePaymentOptionRequest,
    CreateInvoiceRequest,
    CreatePublicInvoiceRequest,
    InvoiceAccountResponse,
    InvoicePageResponse,
    InvoicePublicResponse,
    NewInvoice,
    PaymentCheckRequest,
    PaymentCheckResponse,
    RefundOfferListResponse,
    RefundRequestRequest,
)
from app.payments.invoices.offered_chains import OfferedChainsResolver
from app.payments.invoices.svg_image_response import SVGImageResponse
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.payments.settlements.enums import SettlementErrorCode
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.enums import RequestErrorCode
from app.shared.models import SINGLE_LINE_PATTERN
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX, DEFAULT_PAGE_LIMIT, InvoiceIDPath, PageCursor, PageLimit

invoices_router = APIRouter(prefix=API_PREFIX, tags=["invoices"])

NO_STORE_HEADERS = {"Cache-Control": "no-store"}

# Every refusal of making an invoice that the request alone can cause, with or without an account.
INVOICE_CREATION_ERRORS = (
    RequestErrorCode.VALIDATION_ERROR,
    RequestErrorCode.AMOUNT_INVALID,
    RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS,
    InvoiceErrorCode.AMOUNT_BELOW_MINIMUM,
    InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM,
    InvoiceErrorCode.CRYPTO_PRICE_NEEDS_ONE_ASSET,
    ChainErrorCode.NO_ASSET_PICKED,
    InvoiceErrorCode.MONERO_WITH_OTHER_CHAINS,
    InvoiceErrorCode.DESTINATION_REQUIRED,
    InvoiceErrorCode.DESTINATION_IS_CONTRACT,
    InvoiceErrorCode.DESTINATION_IS_DEPOSIT_ADDRESS,
    InvoiceErrorCode.DESTINATION_NOT_PAYABLE,
    ChainErrorCode.CHAIN_NOT_ENABLED,
    ChainErrorCode.ASSET_NOT_SUPPORTED,
    ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
    RequestErrorCode.TOO_MANY_OPEN_INVOICES,
    ChainErrorCode.FACTORY_NOT_DEPLOYED,
    RequestErrorCode.PRICE_UNAVAILABLE,
    RequestErrorCode.SERVICE_UNAVAILABLE,
)
# The payer's routes on an invoice another party made.
PUBLIC_INVOICE_ERRORS = (RequestErrorCode.VALIDATION_ERROR, InvoiceErrorCode.INVOICE_NOT_FOUND)


@invoices_router.post(
    "/public/invoices",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        InvoiceErrorCode.DESTINATION_REQUIRED,
        *INVOICE_CREATION_ERRORS,
        AccountErrorCode.ORIGIN_MISMATCH,
        RequestErrorCode.PUBLIC_INVOICE_CAPACITY_REACHED,
    ),
)
async def create_public_invoice(
    invoice_request: CreatePublicInvoiceRequest,
    *,
    account_access: OptionalAccountAccessDependency,
    client_ip_address: ClientIPAddressDependency,
    invoice_service: InvoiceServiceDependency,
    account_preferences_service: AccountPreferencesServiceDependency,
) -> InvoicePublicResponse:
    """Makes a USD invoice, signed in or not, and the payer picks the network and coin from ``accepted_assets``, or from
    every coin of every enabled EVM network when you leave it out. Signed out ``destination_address`` is required, and
    each network has a 30 minute payment window and a 1% accepted shortfall. Signed in it defaults to your payout
    address, the invoice is yours, its coins become your starting coins, and each network takes the window and shortfall
    you saved for it, if any."""
    destination_address = invoice_request.destination_address or (
        account_access.payout_address if account_access is not None else None
    )
    if destination_address is None:
        raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.DESTINATION_REQUIRED)
    amount = BaseUnitConverter().parse_decimal_amount(invoice_request.price.amount)
    offer = OfferedChainsResolver(invoice_service.chains_service).resolve_public_invoice_offer(
        invoice_request.accepted_assets,
        invoiceable_evm_chain_keys=invoice_service.list_invoiceable_evm_chain_keys()
        if invoice_request.accepted_assets is None
        else [],
    )
    invoice = await invoice_service.create_invoice(
        NewInvoice(
            chain_keys=offer.chain_keys,
            defaulted_chains=offer.defaulted_chains,
            amount=amount,
            currency=invoice_request.price.currency.value,
            assets=offer.assets,
            assets_by_chain=offer.assets_by_chain,
            destination_address=destination_address,
            account_id=account_access.account_id if account_access is not None else None,
            note=invoice_request.note,
            # Signed in, each chain's payment window and shortfall are the account's saved ones for it, else the
            # server's; signed out, the server's.
        ),
        client_ip_address=client_ip_address,
    )
    if account_access is not None:
        await account_preferences_service.save_accepted_asset_symbols(
            account_access, accepted_asset_symbols_by_chain=invoice_service.offered_assets_of_invoice(invoice)
        )
    return await invoice_service.read_public_invoice(invoice.id)


@invoices_router.post(
    "/invoices",
    status_code=201,
    responses=ErrorResponseDescriber().describe_error_responses(
        *INVOICE_CREATION_ERRORS,
        RequestErrorCode.CALLBACK_URL_NEEDS_WEBHOOK,
        RequestErrorCode.WEBHOOK_URL_INVALID,
        RequestErrorCode.WEBHOOK_URL_NOT_PUBLIC,
        AccountErrorCode.ORIGIN_MISMATCH,
        InvoiceErrorCode.INVOICE_NOT_REPLACEABLE,
        MoneroWalletErrorCode.MONERO_WALLET_MISSING,
        MoneroWalletErrorCode.MONERO_WALLET_CHANGE_CONFLICT,
        MoneroWalletErrorCode.MONERO_LOOKAHEAD_EXHAUSTED,
        RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE,
    ),
)
async def create_account_invoice(
    invoice_request: CreateInvoiceRequest,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    client_ip_address: ClientIPAddressDependency,
    invoice_service: InvoiceServiceDependency,
    account_preferences_service: AccountPreferencesServiceDependency,
) -> InvoiceAccountResponse:
    """Makes an invoice on your account, by session or API token, and a repeated ``order_id`` answers the invoice
    already made with it. Left out, ``accepted_assets`` offers every enabled EVM network with your saved coins there
    (or, for a price in a coin, that coin), and ``lifetime_seconds`` and ``underpayment_tolerance_percent`` take your
    saved default for each network, else 30 minutes and 1%. In the browser a fiat invoice's coins become your starting
    coins, while an API token changes no setting."""
    match account_access:
        case AccountAPITokenAccess():
            creation_channel = InvoiceCreationChannel.API_TOKEN
        case AccountAccess():
            creation_channel = InvoiceCreationChannel.WEB
    currency = invoice_request.price.currency.upper()
    offer = AccountInvoiceOfferResolver().resolve_account_invoice_offer(
        invoice_request.accepted_assets,
        invoiceable_evm_chain_keys=invoice_service.list_invoiceable_evm_chain_keys()
        if invoice_request.accepted_assets is None
        else [],
        currency=currency,
        accepted_asset_symbols_by_chain=account_access.accepted_asset_symbols_by_chain,
    )
    invoice = await invoice_service.create_invoice(
        NewInvoice(
            chain_keys=offer.chain_keys,
            defaulted_chains=offer.defaulted_chains,
            amount=BaseUnitConverter().parse_decimal_amount(invoice_request.price.amount),
            currency=currency,
            assets=offer.assets,
            assets_by_chain=offer.assets_by_chain,
            destination_address=invoice_request.destination_address or account_access.payout_address,
            account_id=account_access.account_id,
            allow_contract_destination=invoice_request.allow_contract_destination,
            note=invoice_request.note,
            order_id=invoice_request.order_id,
            lifetime_seconds=invoice_request.lifetime_seconds,
            accuracy_percent=invoice_request.underpayment_tolerance_percent,
            underpaid_open_until=invoice_request.underpaid_open_until,
            return_url=invoice_request.return_url,
            success_url=invoice_request.success_url,
            callback_url=invoice_request.callback_url,
            metadata=invoice_request.metadata,
            replace_expired=invoice_request.replace_expired,
        ),
        client_ip_address=client_ip_address,
        creation_channel=creation_channel,
    )
    match account_access:
        case AccountAccess() if invoice.fiat_currency is not None:
            await account_preferences_service.save_accepted_asset_symbols(
                account_access, accepted_asset_symbols_by_chain=invoice_service.offered_assets_of_invoice(invoice)
            )
        case _:
            pass
    return await invoice_service.read_account_invoice(invoice.id, account_id=account_access.account_id)


@invoices_router.get(
    "/invoices",
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, RequestErrorCode.CONFLICTING_FIELDS, RequestErrorCode.CURSOR_INVALID
    ),
)
async def list_account_invoices(
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_service: InvoiceServiceDependency,
    status: InvoiceStatus | None = None,
    order_id: str | None = Query(default=None, min_length=1, max_length=128, pattern=SINGLE_LINE_PATTERN),
    order_id_prefix: str | None = Query(default=None, min_length=1, max_length=128, pattern=SINGLE_LINE_PATTERN),
    paid_from: datetime | None = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> InvoicePageResponse:
    """Newest first, by session or API token. ``order_id`` narrows it to the one invoice made with it (0 or 1 items),
    ``order_id_prefix`` to those whose ``order_id`` starts with it (paged); not both. ``paid_from`` leaves only those paid
    then or later, whenever they were made; a time without a zone is UTC."""
    response.headers.update(NO_STORE_HEADERS)
    if paid_from is not None and paid_from.tzinfo is None:
        paid_from = paid_from.replace(tzinfo=UTC)
    return await invoice_service.list_account_invoices(
        account_access.account_id,
        status=status,
        page_limit=limit,
        cursor=cursor,
        order_id=order_id,
        order_id_prefix=order_id_prefix,
        paid_from=paid_from,
    )


@invoices_router.get(
    "/invoices/export.csv",
    response_class=CSVStreamingResponse,
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, RequestErrorCode.TIME_RANGE_INVALID
    ),
)
async def export_account_invoices_csv(
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_export_service: InvoiceExportServiceDependency,
    status: InvoiceStatus | None = None,
    created_from: datetime | None = None,
    created_before: datetime | None = None,
) -> CSVStreamingResponse:
    """The account's invoices and their payments, wrong-coin payments, sweeps and refunds as CSV, by session or API
    token, oldest first, streamed. ``created_from`` (inclusive) and ``created_before`` (exclusive) bound the invoices'
    creation time; a time without a zone is UTC."""
    # Declared before ``/invoices/{invoice_id}``, which would otherwise match the path.
    if created_from is not None and created_from.tzinfo is None:
        created_from = created_from.replace(tzinfo=UTC)
    if created_before is not None and created_before.tzinfo is None:
        created_before = created_before.replace(tzinfo=UTC)
    if created_from is not None and created_before is not None and created_from >= created_before:
        raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.TIME_RANGE_INVALID)
    file_name = f"pay-7331-invoices-{datetime.now(UTC):%Y%m%d}.csv"
    return CSVStreamingResponse(
        invoice_export_service.stream_account_invoices_csv(
            account_access.account_id, status=status, created_from=created_from, created_before=created_before
        ),
        headers={**NO_STORE_HEADERS, "Content-Disposition": f'attachment; filename="{file_name}"'},
    )


@invoices_router.get(
    "/invoices/{invoice_id}", responses=ErrorResponseDescriber().describe_error_responses(*PUBLIC_INVOICE_ERRORS)
)
async def read_account_invoice(
    invoice_id: InvoiceIDPath,
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_service: InvoiceServiceDependency,
) -> InvoiceAccountResponse:
    """By session or API token; another account's invoice is 404."""
    response.headers.update(NO_STORE_HEADERS)
    return await invoice_service.read_account_invoice(invoice_id, account_id=account_access.account_id)


@invoices_router.post(
    "/invoices/{invoice_id}/cancel",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        AccountErrorCode.ORIGIN_MISMATCH,
        InvoiceErrorCode.INVOICE_CANCELLED,
        InvoiceErrorCode.INVOICE_EXPIRED,
        InvoiceErrorCode.INVOICE_HAS_PAYMENT,
        InvoiceErrorCode.INVOICE_PAYMENT_UNDERWAY,
        ChainErrorCode.CHAIN_NOT_ENABLED,
    ),
)
async def cancel_invoice(
    invoice_id: InvoiceIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_service: InvoiceServiceDependency,
) -> InvoiceAccountResponse:
    """By session or API token: only an invoice with nothing received, so no money moves."""
    return await invoice_service.cancel_invoice(invoice_id, account_id=account_access.account_id)


@invoices_router.post(
    "/invoices/{invoice_id}/accept-partial-payment",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        AccountErrorCode.ORIGIN_MISMATCH,
        InvoiceErrorCode.INVOICE_NOT_UNDERPAID,
        InvoiceErrorCode.INVOICE_ALREADY_REFUNDED,
        ChainErrorCode.CHAIN_NOT_ENABLED,
    ),
)
async def accept_partial_payment(
    invoice_id: InvoiceIDPath,
    *,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_service: InvoiceServiceDependency,
) -> InvoiceAccountResponse:
    """By session or API token: the money goes only to the destination the invoice was made with."""
    return await invoice_service.accept_partial(invoice_id, account_id=account_access.account_id)


@invoices_router.post(
    "/invoices/{invoice_id}/refunds",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        AccountErrorCode.ORIGIN_MISMATCH,
        RequestErrorCode.AMOUNT_INVALID,
        RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS,
        InvoiceErrorCode.REFUND_AMOUNT_TOO_LARGE,
        InvoiceErrorCode.REFUND_RECEIVER_PAID_DIRECTLY,
        InvoiceErrorCode.NOTHING_TO_REFUND,
        InvoiceErrorCode.INVOICE_PAYMENT_UNDERWAY,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
    ),
)
async def create_account_refund(
    invoice_id: InvoiceIDPath,
    *,
    refund_request: AccountRefundRequest,
    account_access: AccountAccessDependency,
    invoice_service: InvoiceServiceDependency,
) -> InvoiceAccountResponse:
    """By session only: back to an address that paid the invoice, at most what is refundable to it, from the operator's
    float. Only on an overpaid or underpaid invoice paid to the operator."""
    return await invoice_service.create_account_refund(
        invoice_id,
        account_id=account_access.account_id,
        to_address=refund_request.to_address,
        amount_text=refund_request.amount,
    )


@invoices_router.get(
    "/public/invoices/{invoice_id}", responses=ErrorResponseDescriber().describe_error_responses(*PUBLIC_INVOICE_ERRORS)
)
async def read_public_invoice(
    invoice_id: InvoiceIDPath, *, response: Response, invoice_service: InvoiceServiceDependency
) -> InvoicePublicResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await invoice_service.read_public_invoice(invoice_id)


@invoices_router.get(
    "/public/invoices/{invoice_id}/qr.svg",
    response_class=SVGImageResponse,
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS, InvoiceErrorCode.ASSET_NOT_PICKED
    ),
)
async def read_invoice_qr_code(
    invoice_id: InvoiceIDPath, *, invoice_service: InvoiceServiceDependency, kind: QRKind = QRKind.PAYMENT
) -> SVGImageResponse:
    """The payment URI (or only the deposit address) as a QR code, once a coin is picked."""
    svg = await invoice_service.render_invoice_qr_svg(invoice_id, address_only=kind == QRKind.ADDRESS)
    return SVGImageResponse(content=svg, headers=NO_STORE_HEADERS)


@invoices_router.post(
    "/public/invoices/{invoice_id}/payment-option",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        InvoiceErrorCode.INVOICE_CANCELLED,
        InvoiceErrorCode.INVOICE_EXPIRED,
        InvoiceErrorCode.ASSET_ALREADY_PICKED,
        InvoiceErrorCode.CHAIN_REQUIRED,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
        InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM,
        ChainErrorCode.FACTORY_NOT_DEPLOYED,
        RequestErrorCode.PRICE_UNAVAILABLE,
        RequestErrorCode.SERVICE_UNAVAILABLE,
    ),
)
async def choose_invoice_payment_option(
    invoice_id: InvoiceIDPath,
    *,
    option_request: ChoosePaymentOptionRequest,
    invoice_service: InvoiceServiceDependency,
) -> InvoicePublicResponse:
    """The payer's pick of a coin on a network: starts the quote and the payment window."""
    return await invoice_service.choose_asset(
        invoice_id, chain_key=option_request.chain_id, asset_symbol=option_request.asset_symbol
    )


@invoices_router.post(
    "/public/invoices/{invoice_id}/quote",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        InvoiceErrorCode.QUOTE_NOT_REFRESHABLE,
        InvoiceErrorCode.QUOTE_BLOCKED_BY_REFUND,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.ASSET_NOT_SUPPORTED,
        RequestErrorCode.PRICE_UNAVAILABLE,
    ),
)
async def refresh_invoice_quote(
    invoice_id: InvoiceIDPath, *, invoice_service: InvoiceServiceDependency
) -> InvoicePublicResponse:
    """A fresh quote for the rest of an open underpaid fiat invoice."""
    return await invoice_service.refresh_quote(invoice_id)


@invoices_router.post(
    "/public/invoices/{invoice_id}/payment-checks",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        InvoiceErrorCode.ASSET_NOT_PICKED,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        RequestErrorCode.SERVICE_UNAVAILABLE,
        RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE,
    ),
)
async def check_invoice_payment(
    invoice_id: InvoiceIDPath,
    *,
    check_request: PaymentCheckRequest,
    payment_checks_service: PaymentChecksServiceDependency,
) -> PaymentCheckResponse:
    """The payer's "I paid": rereads the deposit, or looks up a pasted transaction hash. Rate limited as a public
    write; records only what the chain proves and never credits the invoice."""
    return await payment_checks_service.check_invoice_payment(
        invoice_id, transaction_hash_text=check_request.transaction_hash
    )


@invoices_router.post(
    "/public/invoices/{invoice_id}/refund-offers",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        InvoiceErrorCode.REFUND_RECEIVER_PAID_DIRECTLY,
        InvoiceErrorCode.REFUND_TOO_EARLY,
        InvoiceErrorCode.REFUND_UNDERWAY,
        InvoiceErrorCode.NOTHING_TO_REFUND,
        InvoiceErrorCode.INVOICE_PAYMENT_UNDERWAY,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        RequestErrorCode.PRICE_UNAVAILABLE,
    ),
)
async def create_refund_offers(
    invoice_id: InvoiceIDPath, *, invoice_service: InvoiceServiceDependency
) -> RefundOfferListResponse:
    """A message per refundable sender, to sign with the wallet that paid; each offer is short-lived."""
    return await invoice_service.create_refund_offers(invoice_id)


@invoices_router.post(
    "/public/invoices/{invoice_id}/refund-requests",
    responses=ErrorResponseDescriber().describe_error_responses(
        *PUBLIC_INVOICE_ERRORS,
        SettlementErrorCode.REFUND_SIGNATURE_INVALID,
        SettlementErrorCode.REFUND_OFFER_NOT_FOUND,
        SettlementErrorCode.REFUND_OFFER_USED,
        InvoiceErrorCode.REFUND_AMOUNT_TOO_LARGE,
        InvoiceErrorCode.REFUND_RECEIVER_PAID_DIRECTLY,
        InvoiceErrorCode.NOTHING_TO_REFUND,
        InvoiceErrorCode.INVOICE_PAYMENT_UNDERWAY,
        ChainErrorCode.CHAIN_NOT_ENABLED,
    ),
)
async def request_refund(
    invoice_id: InvoiceIDPath,
    *,
    refund_request: RefundRequestRequest,
    invoice_service: InvoiceServiceDependency,
) -> InvoicePublicResponse:
    """A refund of an offer, signed by the sender it names."""
    return await invoice_service.request_signed_refund(
        invoice_id, nonce=refund_request.nonce, signature=refund_request.signature
    )
