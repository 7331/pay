"""The account's Monero wallet routes, session only. Here, not in accounts or monero_wallets: the view reads this
domain's Monero payments, and the change needs the accounts domain's passkey check and records an account event
(monero_wallet_settings_service.py)."""

from fastapi import APIRouter, Query, Response
from pydantic import JsonValue

from app.payments.accounts.dependencies import AccountAccessDependency
from app.payments.accounts.enums import AccountErrorCode
from app.payments.chains.enums import ChainErrorCode
from app.payments.invoices.dependencies import MoneroWalletSettingsServiceDependency
from app.payments.invoices.models import (
    ConfirmMoneroLookaheadRequest,
    MoneroWalletChangeOptionsRequest,
    MoneroWalletSettingsResponse,
    SetMoneroWalletRequest,
)
from app.payments.monero_wallets.enums import MoneroWalletErrorCode
from app.shared.enums import RequestErrorCode
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX

monero_wallet_router = APIRouter(prefix=API_PREFIX, tags=["monero wallet"])

NO_STORE_HEADERS = {"Cache-Control": "no-store"}
MONERO_CHAIN_ERRORS = (
    RequestErrorCode.VALIDATION_ERROR,
    ChainErrorCode.CHAIN_NOT_ENABLED,
    ChainErrorCode.CHAIN_KIND_NOT_SUPPORTED,
)


@monero_wallet_router.get(
    "/account/monero-wallet", responses=ErrorResponseDescriber().describe_error_responses(*MONERO_CHAIN_ERRORS)
)
async def read_account_monero_wallet(
    *,
    response: Response,
    account_access: AccountAccessDependency,
    monero_wallet_settings_service: MoneroWalletSettingsServiceDependency,
    chain_id: str | None = Query(default=None, max_length=32),
) -> MoneroWalletSettingsResponse:
    """The enabled Monero chains and the account's wallet of ``chain_id`` (the first Monero chain when left out), or
    null; never the view key."""
    response.headers.update(NO_STORE_HEADERS)
    return await monero_wallet_settings_service.read_wallet_settings(account_access.account_id, chain_key=chain_id)


@monero_wallet_router.post(
    "/account/monero-wallet/change-options",
    responses=ErrorResponseDescriber().describe_error_responses(*MONERO_CHAIN_ERRORS, AccountErrorCode.ORIGIN_MISMATCH),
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
    responses=ErrorResponseDescriber().describe_error_responses(
        *MONERO_CHAIN_ERRORS,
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
    responses=ErrorResponseDescriber().describe_error_responses(
        *MONERO_CHAIN_ERRORS, AccountErrorCode.ORIGIN_MISMATCH, MoneroWalletErrorCode.MONERO_WALLET_MISSING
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
