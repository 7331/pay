"""Invoice routes, thin: anyone's one-tap invoice, the signed-in account's own invoices under the passkey session
cookie or its API token, and the payer's public, rate-limited routes. Refunds stay session only: they pay from the
operator float."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import JsonValue

from app.lifespan.dependencies import ClientIPAddressDependency
from app.payments.accounts.dependencies import (
    AccountAccessDependency,
    AccountOrAPITokenAccessDependency,
    OptionalAccountAccessDependency,
)
from app.payments.accounts.enums import AccountErrorCode
from app.payments.chains.enums import ChainErrorCode
from app.payments.invoices.dependencies import (
    InvoiceExportServiceDependency,
    InvoiceServiceDependency,
    MoneroWalletSettingsServiceDependency,
    PaymentChecksServiceDependency,
)
from app.payments.invoices.enums import InvoiceErrorCode, InvoiceStatus, QRKind
from app.payments.invoices.models import (
    AccountRefundRequest,
    ChoosePaymentOptionRequest,
    ConfirmMoneroLookaheadRequest,
    CreateInvoiceRequest,
    CreatePublicInvoiceRequest,
    InvoiceAccountResponse,
    InvoicePageResponse,
    InvoicePublicResponse,
    MoneroWalletChangeOptionsRequest,
    MoneroWalletSettingsResponse,
    PaymentCheckRequest,
    PaymentCheckResponse,
    RefundOfferListResponse,
    RefundRequestRequest,
    SetMoneroWalletRequest,
)
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.payments.settlements.enums import SettlementErrorCode
from app.shared.configuration import API_PREFIX, DEFAULT_PAGE_LIMIT
from app.shared.enums import RequestErrorCode
from app.shared.models import SINGLE_LINE_PATTERN
from app.shared.openapi_error_responses import describe_error_responses
from app.shared.path_parameters import NO_STORE_HEADERS, InvoiceIDPath, PageCursor, PageLimit

invoices_router = APIRouter(prefix=API_PREFIX, tags=["invoices"])
# The account's Monero wallet routes, session only. Here, not in accounts or monero_wallets: the view reads this
# domain's Monero payments, and the change needs the accounts domain's passkey check and records an account event.
monero_wallet_router = APIRouter(prefix=API_PREFIX, tags=["monero wallet"])

# Every error of making an invoice that the request alone can cause, with or without an account.
# constant: two route decorators document this table, too long for either, while the file loads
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
    ChainErrorCode.CHAIN_TURNED_OFF,
    ChainErrorCode.ASSET_NOT_SUPPORTED,
    ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
    RequestErrorCode.TOO_MANY_OPEN_INVOICES,
    ChainErrorCode.FACTORY_NOT_DEPLOYED,
    RequestErrorCode.PRICE_UNAVAILABLE,
    RequestErrorCode.SERVICE_UNAVAILABLE,
)


class CSVStreamingResponse(StreamingResponse):
    """CSV text, streamed; Starlette adds ``charset=utf-8`` to the header of a ``text/`` type."""

    media_type = "text/csv"


class SVGImageResponse(Response):
    """An SVG image: its media type set on the class, so the OpenAPI document names it
    (https://fastapi.tiangolo.com/advanced/custom-response/)."""

    media_type = "image/svg+xml"


@invoices_router.post(
    "/public/invoices",
    status_code=201,
    responses=describe_error_responses(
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
) -> InvoicePublicResponse:
    """Makes a USD invoice, signed in or not, and the payer picks the network and coin from ``accepted_assets``, or from
    every coin of every enabled EVM network when you leave it out. Signed out ``destination_address`` is required, and
    each network has a 30 minute payment window and a 1% accepted shortfall. Signed in it defaults to your payout
    address, the invoice is yours, its coins become your starting coins, and each network takes the window and shortfall
    you saved for it, if any."""
    return await invoice_service.create_public_invoice(
        invoice_request, account_access=account_access, client_ip_address=client_ip_address
    )


@invoices_router.post(
    "/invoices",
    status_code=201,
    responses=describe_error_responses(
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
) -> InvoiceAccountResponse:
    """Makes an invoice on your account, by session or API token, and a repeated ``order_id`` answers the invoice
    already made with it. Left out, ``accepted_assets`` offers every enabled EVM network with your saved coins there
    (or, for a price in a coin, that coin), and ``lifetime_seconds`` and ``underpayment_tolerance_percent`` take your
    saved default for each network, else 30 minutes and 1%. In the browser a fiat invoice's coins become your starting
    coins, while an API token changes no setting."""
    return await invoice_service.create_account_invoice(
        invoice_request, account_access=account_access, client_ip_address=client_ip_address
    )


@invoices_router.get(
    "/invoices",
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, RequestErrorCode.CONFLICTING_FIELDS, RequestErrorCode.CURSOR_INVALID
    ),
)
async def list_account_invoices(
    *,
    response: Response,
    account_access: AccountOrAPITokenAccessDependency,
    invoice_service: InvoiceServiceDependency,
    status: InvoiceStatus | None = None,
    order_id: Annotated[str | None, Query(min_length=1, max_length=128, pattern=SINGLE_LINE_PATTERN)] = None,
    order_id_prefix: Annotated[str | None, Query(min_length=1, max_length=128, pattern=SINGLE_LINE_PATTERN)] = None,
    paid_from: datetime | None = None,
    limit: PageLimit = DEFAULT_PAGE_LIMIT,
    cursor: PageCursor = None,
) -> InvoicePageResponse:
    """Newest first, by session or API token. ``order_id`` narrows it to the one invoice made with it (0 or 1 items),
    ``order_id_prefix`` to those whose ``order_id`` starts with it (paged); not both. ``paid_from`` leaves only those paid
    then or later, whenever they were made; a time without a zone is UTC."""
    response.headers.update(NO_STORE_HEADERS)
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
    responses=describe_error_responses(RequestErrorCode.VALIDATION_ERROR, RequestErrorCode.TIME_RANGE_INVALID),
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
    file_name, csv_text = invoice_export_service.export_account_invoices(
        account_access.account_id, status=status, created_from=created_from, created_before=created_before
    )
    return CSVStreamingResponse(
        csv_text, headers={**NO_STORE_HEADERS, "Content-Disposition": f'attachment; filename="{file_name}"'}
    )


@invoices_router.get(
    "/invoices/{invoice_id}",
    responses=describe_error_responses(RequestErrorCode.VALIDATION_ERROR, InvoiceErrorCode.INVOICE_NOT_FOUND),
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    "/public/invoices/{invoice_id}",
    responses=describe_error_responses(RequestErrorCode.VALIDATION_ERROR, InvoiceErrorCode.INVOICE_NOT_FOUND),
)
async def read_public_invoice(
    invoice_id: InvoiceIDPath, *, response: Response, invoice_service: InvoiceServiceDependency
) -> InvoicePublicResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await invoice_service.read_public_invoice(invoice_id)


@invoices_router.get(
    "/public/invoices/{invoice_id}/qr.svg",
    response_class=SVGImageResponse,
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
        InvoiceErrorCode.ASSET_NOT_PICKED,
        ChainErrorCode.CHAIN_NOT_ENABLED,
    ),
)
async def read_invoice_qr_code(
    invoice_id: InvoiceIDPath, *, invoice_service: InvoiceServiceDependency, kind: QRKind = QRKind.PAYMENT
) -> SVGImageResponse:
    """The payment URI (or only the deposit address) as a QR code, once a coin is picked."""
    svg = await invoice_service.render_invoice_qr_svg(invoice_id, kind=kind)
    return SVGImageResponse(content=svg, headers=NO_STORE_HEADERS)


@invoices_router.post(
    "/public/invoices/{invoice_id}/payment-option",
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        InvoiceErrorCode.INVOICE_NOT_FOUND,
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


# The account's Monero wallet


@monero_wallet_router.get(
    "/account/monero-wallet",
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR, ChainErrorCode.CHAIN_NOT_ENABLED, ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED
    ),
)
async def read_account_monero_wallet(
    *,
    response: Response,
    account_access: AccountAccessDependency,
    monero_wallet_settings_service: MoneroWalletSettingsServiceDependency,
    chain_id: Annotated[str | None, Query(max_length=32)] = None,
) -> MoneroWalletSettingsResponse:
    """The enabled Monero chains and the account's wallet of ``chain_id`` (the first Monero chain when left out), or
    null; never the view key."""
    response.headers.update(NO_STORE_HEADERS)
    return await monero_wallet_settings_service.read_wallet_settings(account_access.account_id, chain_key=chain_id)


@monero_wallet_router.post(
    "/account/monero-wallet/change-options",
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        AccountErrorCode.ORIGIN_MISMATCH,
    ),
)
async def create_account_monero_wallet_change_options(
    options_request: MoneroWalletChangeOptionsRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    monero_wallet_settings_service: MoneroWalletSettingsServiceDependency,
) -> dict[str, JsonValue]:
    """WebAuthn request options for the passkey check a wallet change needs, bound to the wallet in the body."""
    response.headers.update(NO_STORE_HEADERS)
    return await monero_wallet_settings_service.create_change_options(
        account_access, chain_key=options_request.chain_id, primary_address=options_request.primary_address
    )


@monero_wallet_router.put(
    "/account/monero-wallet",
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        MoneroWalletErrorCode.MONERO_ADDRESS_INVALID,
        MoneroWalletErrorCode.MONERO_VIEW_KEY_MISMATCH,
        AccountErrorCode.PASSKEY_RESPONSE_INVALID,
        AccountErrorCode.PASSKEY_CHALLENGE_EXPIRED,
        AccountErrorCode.ORIGIN_MISMATCH,
        AccountErrorCode.PASSKEY_NOT_FOR_THIS_ACCOUNT,
        MoneroWalletErrorCode.MONERO_WALLET_UNCHANGED,
        MoneroWalletErrorCode.MONERO_ADDRESS_TAKEN,
        MoneroWalletErrorCode.MONERO_WALLET_CHANGE_CONFLICT,
        RequestErrorCode.MONERO_SIDECAR_UNAVAILABLE,
    ),
)
async def set_account_monero_wallet(
    set_request: SetMoneroWalletRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    monero_wallet_settings_service: MoneroWalletSettingsServiceDependency,
) -> MoneroWalletSettingsResponse:
    """Sets the account's wallet of ``chain_id`` once the scanner accepts the address and view key and the passkey
    check made for this wallet verifies. Invoices already made keep their wallet."""
    response.headers.update(NO_STORE_HEADERS)
    return await monero_wallet_settings_service.set_wallet(
        account_access,
        chain_key=set_request.chain_id,
        primary_address=set_request.primary_address,
        private_view_key=set_request.private_view_key,
        credential_json=set_request.credential,
    )


@monero_wallet_router.post(
    "/account/monero-wallet/lookahead-confirmations",
    responses=describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        ChainErrorCode.CHAIN_NOT_ENABLED,
        ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
        AccountErrorCode.ORIGIN_MISMATCH,
        MoneroWalletErrorCode.MONERO_WALLET_MISSING,
    ),
)
async def confirm_account_monero_wallet_lookahead(
    confirmation_request: ConfirmMoneroLookaheadRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    monero_wallet_settings_service: MoneroWalletSettingsServiceDependency,
) -> MoneroWalletSettingsResponse:
    """The receiver ran ``set subaddress-lookahead 50:1000``: the wallet's gap guard trusts 1000 minors."""
    response.headers.update(NO_STORE_HEADERS)
    return await monero_wallet_settings_service.confirm_lookahead(
        account_access, chain_key=confirmation_request.chain_id
    )
