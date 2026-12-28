"""The webhook and Discord webhook routes of ``/settings`` (PLAN.md sections 7, 8.3 and 8.4). They take a signed-in
session only, since an API token must not move where payment news goes. Setting either URL and rotating the secret also
need a fresh passkey check."""

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import JsonValue

from app.lifespan.dependencies import DatabaseSession, ResourcesDependency
from app.payments.account_webhooks.discord_service import AccountDiscordWebhookService
from app.payments.account_webhooks.enums import AccountWebhookErrorCode
from app.payments.account_webhooks.models import (
    AccountDiscordWebhookResponse,
    AccountWebhookDeliveryResponse,
    AccountWebhookResponse,
    ChangedAccountWebhookResponse,
    RotateAccountWebhookSecretRequest,
    SendTestWebhookEventRequest,
    SetAccountDiscordWebhookRequest,
    SetAccountWebhookRequest,
    SetOperatorAlertRepeatRequest,
)
from app.payments.account_webhooks.service import AccountWebhookService
from app.payments.accounts.dependencies import AccountAccessDependency
from app.payments.accounts.enums import AccountErrorCode
from app.payments.accounts.router import FRESH_PASSKEY_CHECK_ERRORS, NO_STORE_HEADERS
from app.payments.chains.enums import ChainErrorCode
from app.shared.enums import RequestErrorCode
from app.shared.openapi_error_responses import ErrorResponseDescriber
from app.shared.path_params import API_PREFIX

account_webhooks_router = APIRouter(prefix=API_PREFIX)

DISCORD_WEBHOOK_CHANGES_PER_DAY = 10
SECONDS_PER_DAY = 86400


def get_account_webhook_service(session: DatabaseSession, *, resources: ResourcesDependency) -> AccountWebhookService:
    return AccountWebhookService(
        session,
        public_base_url=resources.invoice_wiring.public_base_url,
        chains_service=resources.chains_service,
        invoice_salt_seed=resources.invoice_wiring.invoice_settings.invoice_salt_seed,
        allow_private_hosts=resources.webhook_allow_private_hosts,
    )


AccountWebhookServiceDependency = Annotated[AccountWebhookService, Depends(get_account_webhook_service)]
# Public ids: a prefix and 22 base58 characters (app/shared/identifiers.py).
AccountWebhookDeliveryIDPath = Annotated[str, Path(pattern=r"^whd_[1-9A-HJ-NP-Za-km-z]{22}$")]


def get_account_discord_webhook_service(
    session: DatabaseSession, *, resources: ResourcesDependency
) -> AccountDiscordWebhookService:
    return AccountDiscordWebhookService(
        session,
        public_base_url=resources.invoice_wiring.public_base_url,
        chains_service=resources.chains_service,
        invoice_salt_seed=resources.invoice_wiring.invoice_settings.invoice_salt_seed,
        operator_alert_account_id=resources.operator_alert_account_id,
    )


AccountDiscordWebhookServiceDependency = Annotated[
    AccountDiscordWebhookService, Depends(get_account_discord_webhook_service)
]


@account_webhooks_router.get("/account/webhook", tags=["webhooks"])
async def read_account_webhook(
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_webhook_service: AccountWebhookServiceDependency,
) -> AccountWebhookResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await account_webhook_service.read_account_webhook(account_access.account_id)


@account_webhooks_router.post("/account/webhook/change-options", tags=["webhooks"])
async def create_account_webhook_change_options(
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_webhook_service: AccountWebhookServiceDependency,
) -> dict[str, JsonValue]:
    """WebAuthn request options for the passkey check a URL change or a secret rotation needs."""
    response.headers.update(NO_STORE_HEADERS)
    return await account_webhook_service.create_change_options(account_access)


@account_webhooks_router.put(
    "/account/webhook",
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        AccountErrorCode.ORIGIN_MISMATCH,
        RequestErrorCode.WEBHOOK_URL_INVALID,
        RequestErrorCode.WEBHOOK_URL_NOT_PUBLIC,
        *FRESH_PASSKEY_CHECK_ERRORS,
    ),
)
async def set_account_webhook(
    set_request: SetAccountWebhookRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_webhook_service: AccountWebhookServiceDependency,
) -> ChangedAccountWebhookResponse:
    """Sets or changes the URL once the passkey check from ``POST /account/webhook/change-options`` verifies, turning
    a webhook disabled by a 410 back on. The first set answers ``secret``, once."""
    response.headers.update(NO_STORE_HEADERS)
    return await account_webhook_service.set_account_webhook(
        account_access, url=set_request.url, credential_json=set_request.credential
    )


@account_webhooks_router.post(
    "/account/webhook/secret-rotation",
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        AccountErrorCode.ORIGIN_MISMATCH,
        *FRESH_PASSKEY_CHECK_ERRORS,
        AccountWebhookErrorCode.WEBHOOK_NOT_SET,
    ),
)
async def rotate_account_webhook_secret(
    rotation_request: RotateAccountWebhookSecretRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_webhook_service: AccountWebhookServiceDependency,
) -> ChangedAccountWebhookResponse:
    """A new signing secret once the passkey check verifies; the old one stops signing at once. Answers ``secret``,
    once."""
    response.headers.update(NO_STORE_HEADERS)
    return await account_webhook_service.rotate_account_webhook_secret(
        account_access, credential_json=rotation_request.credential
    )


@account_webhooks_router.delete("/account/webhook", status_code=status.HTTP_204_NO_CONTENT, tags=["webhooks"])
async def remove_account_webhook(
    *, account_access: AccountAccessDependency, account_webhook_service: AccountWebhookServiceDependency
) -> None:
    await account_webhook_service.remove_account_webhook(account_access)


@account_webhooks_router.post(
    "/account/webhook/test-events",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        AccountErrorCode.ORIGIN_MISMATCH,
        AccountWebhookErrorCode.EVENT_TYPE_NOT_SUPPORTED,
        AccountWebhookErrorCode.WEBHOOK_NOT_SET,
        AccountWebhookErrorCode.WEBHOOK_DISABLED,
        ChainErrorCode.CHAIN_NOT_ENABLED,
    ),
)
async def send_account_webhook_test_event(
    test_request: SendTestWebhookEventRequest | None = None,
    *,
    account_access: AccountAccessDependency,
    account_webhook_service: AccountWebhookServiceDependency,
    resources: ResourcesDependency,
) -> AccountWebhookDeliveryResponse:
    return await account_webhook_service.queue_test_delivery(
        account_access,
        event_type=(test_request or SendTestWebhookEventRequest()).event_type,
        chains_service=resources.invoice_wiring.chains_service,
        public_base_url=resources.invoice_wiring.public_base_url,
    )


@account_webhooks_router.post(
    "/account/webhook/deliveries/{delivery_id}/resend",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        AccountErrorCode.ORIGIN_MISMATCH,
        AccountWebhookErrorCode.WEBHOOK_NOT_SET,
        AccountWebhookErrorCode.WEBHOOK_DISABLED,
        AccountWebhookErrorCode.WEBHOOK_DELIVERY_NOT_FOUND,
    ),
)
async def resend_account_webhook_delivery(
    delivery_id: AccountWebhookDeliveryIDPath,
    *,
    account_access: AccountAccessDependency,
    account_webhook_service: AccountWebhookServiceDependency,
) -> AccountWebhookDeliveryResponse:
    return await account_webhook_service.resend_delivery(account_access, delivery_public_id=delivery_id)


@account_webhooks_router.get("/account/discord-webhook", tags=["webhooks"])
async def read_account_discord_webhook(
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_discord_webhook_service: AccountDiscordWebhookServiceDependency,
) -> AccountDiscordWebhookResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await account_discord_webhook_service.read_account_discord_webhook(account_access.account_id)


@account_webhooks_router.post("/account/discord-webhook/change-options", tags=["webhooks"])
async def create_account_discord_webhook_change_options(
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_discord_webhook_service: AccountDiscordWebhookServiceDependency,
) -> dict[str, JsonValue]:
    """WebAuthn request options for the passkey check setting a Discord webhook needs."""
    response.headers.update(NO_STORE_HEADERS)
    return await account_discord_webhook_service.create_change_options(account_access)


@account_webhooks_router.put(
    "/account/discord-webhook",
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        AccountErrorCode.ORIGIN_MISMATCH,
        AccountWebhookErrorCode.DISCORD_WEBHOOK_URL_INVALID,
        AccountWebhookErrorCode.DISCORD_WEBHOOK_IN_USE,
        *FRESH_PASSKEY_CHECK_ERRORS,
        RequestErrorCode.TOO_MANY_DISCORD_WEBHOOK_CHANGES,
    ),
)
async def set_account_discord_webhook(
    set_request: SetAccountDiscordWebhookRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_discord_webhook_service: AccountDiscordWebhookServiceDependency,
    resources: ResourcesDependency,
) -> AccountDiscordWebhookResponse:
    response.headers.update(NO_STORE_HEADERS)
    discord_webhook_address = await account_discord_webhook_service.verify_discord_webhook_change(
        account_access, url=set_request.url, credential_json=set_request.credential
    )
    # Counted only once the URL and the passkey check passed: a refused attempt spends none of the day's changes.
    retry_after_seconds = await resources.rate_limiter.seconds_until_admitted(
        f"discord_webhook_change:{account_access.account_id}",
        limit=DISCORD_WEBHOOK_CHANGES_PER_DAY,
        window_seconds=SECONDS_PER_DAY,
    )
    if retry_after_seconds > 0:
        raise HTTPException(
            status_code=HTTPStatus.TOO_MANY_REQUESTS,
            detail=RequestErrorCode.TOO_MANY_DISCORD_WEBHOOK_CHANGES,
            headers={"Retry-After": str(retry_after_seconds)},
        )
    return await account_discord_webhook_service.store_account_discord_webhook(
        account_access, discord_webhook_address=discord_webhook_address
    )


@account_webhooks_router.put(
    "/account/discord-webhook/operator-alert-repeat",
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        RequestErrorCode.VALIDATION_ERROR,
        AccountErrorCode.ORIGIN_MISMATCH,
        AccountWebhookErrorCode.NOT_OPERATOR_ACCOUNT,
        AccountWebhookErrorCode.DISCORD_WEBHOOK_NOT_SET,
    ),
)
async def set_operator_alert_repeat(
    set_request: SetOperatorAlertRepeatRequest,
    *,
    response: Response,
    account_access: AccountAccessDependency,
    account_discord_webhook_service: AccountDiscordWebhookServiceDependency,
) -> AccountDiscordWebhookResponse:
    response.headers.update(NO_STORE_HEADERS)
    return await account_discord_webhook_service.set_operator_alert_repeat_hours(
        account_access, repeat_hours=set_request.operator_alert_repeat_hours
    )


@account_webhooks_router.delete("/account/discord-webhook", status_code=status.HTTP_204_NO_CONTENT, tags=["webhooks"])
async def remove_account_discord_webhook(
    *,
    account_access: AccountAccessDependency,
    account_discord_webhook_service: AccountDiscordWebhookServiceDependency,
) -> None:
    await account_discord_webhook_service.remove_account_discord_webhook(account_access)


@account_webhooks_router.post(
    "/account/discord-webhook/test-messages",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["webhooks"],
    responses=ErrorResponseDescriber().describe_error_responses(
        AccountErrorCode.ORIGIN_MISMATCH, AccountWebhookErrorCode.DISCORD_WEBHOOK_NOT_SET
    ),
)
async def send_account_discord_webhook_test_message(
    *,
    account_access: AccountAccessDependency,
    account_discord_webhook_service: AccountDiscordWebhookServiceDependency,
) -> AccountWebhookDeliveryResponse:
    return await account_discord_webhook_service.queue_test_message(account_access)
