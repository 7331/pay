"""Each account's events. An event is written in the transaction of the change it describes, so
you never get one without the other. An invoice made signed out has no account, so its events are kept and shown to
nobody."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
import re

from fastapi import HTTPException
from pydantic import JsonValue, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.account_events.enums import WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE, AccountEventType
from app.payments.account_events.models import AccountEventPageResponse, AccountEventResponse, ClaimedAccountEvent
from app.payments.account_events.repository import AccountEventRepository
from app.payments.account_events.tables import AccountEvent
from app.payments.accounts.account_passkey_service import AccountPasskeyService
from app.payments.accounts.models import (
    AccountAccess,
    AccountAPITokenAccess,
    AccountPasskeyResponse,
    AccountSessionResponse,
    GatewayDepositAddressCheck,
)
from app.payments.accounts.service import AccountService
from app.payments.chains.service import ChainsService
from app.payments.settlements.models import ReconciliationFinding
from app.shared.enums import RequestErrorCode

# An event's public id: the SSE id, `Last-Event-ID` and the page cursor (the last event of the page).
# constant: the page cursor here and `Last-Event-ID` in stream_service.py have to accept the same ids
ACCOUNT_EVENT_PUBLIC_ID_PATTERN = re.compile(r"evt_[1-9A-HJ-NP-Za-km-z]{22}")


def present_account_event(account_event: AccountEvent) -> AccountEventResponse:
    """Presents a stored event as the API, the stream and the webhooks send it."""
    return AccountEventResponse(
        id=account_event.public_id,
        type=account_event.event_type,
        invoice_id=account_event.invoice_id,
        created_at=account_event.created_at,
        data=account_event.data,
    )


class AccountEventService:
    def __init__(self, session: AsyncSession, *, public_base_url: str, chains_service: ChainsService) -> None:
        self.repository = AccountEventRepository(session=session)
        self.account_service = AccountService(session, public_base_url=public_base_url, chains_service=chains_service)
        self.account_passkey_service = AccountPasskeyService(self.account_service)

    async def record_account_event(
        self, invoice_id: str | None, *, account_id: int | None, event_type: str, data: JsonValue
    ) -> None:
        await self.repository.insert_account_event(invoice_id, account_id=account_id, event_type=event_type, data=data)

    async def resolve_account_event_cursor(self, account_id: int, *, cursor: str) -> int:
        """The internal id the page starts below: that of one of this account's events; 400 for anything else, an unknown
        or another account's event included."""
        if (
            not ACCOUNT_EVENT_PUBLIC_ID_PATTERN.fullmatch(cursor)
            or (
                account_event_id := await self.repository.find_account_event_id_by_public_id(
                    account_id, public_id=cursor
                )
            )
            is None
        ):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CURSOR_INVALID)
        return account_event_id

    async def list_account_events_page(
        self, account_access: AccountAccess | AccountAPITokenAccess, *, cursor: str | None, page_size: int
    ) -> AccountEventPageResponse:
        """The account's events, newest first, paged by id so new ones never shift a page. With an API token you get
        only the events the webhook sends: ``operator.alert`` and ``account.*`` name the operator's problems or the
        account's addresses."""
        account_id = account_access.account_id
        match account_access:
            case AccountAccess():
                webhook_events_only = False
            case AccountAPITokenAccess():
                webhook_events_only = True
        account_events = await self.repository.list_account_events_page(
            account_id,
            before_event_id=(
                await self.resolve_account_event_cursor(account_id, cursor=cursor) if cursor is not None else None
            ),
            limit=page_size + 1,
            webhook_events_only=webhook_events_only,
        )
        page_events = account_events[:page_size]
        return AccountEventPageResponse(
            items=[present_account_event(account_event) for account_event in page_events],
            next_cursor=page_events[-1].public_id if len(account_events) > page_size else None,
        )

    async def count_invoice_events(
        self, invoice_ids: list[str], *, event_types: list[str]
    ) -> dict[tuple[str, str], int]:
        """Rows per (invoice id, event type); reconcile compares them with the operations' outcomes."""
        return await self.repository.count_invoice_events(invoice_ids, event_types=event_types) if invoice_ids else {}

    async def list_invoice_ids_with_events(self, invoice_ids: list[str]) -> set[str]:
        """Those of the invoices that have any event at all."""
        return await self.repository.list_invoice_ids_with_events(invoice_ids) if invoice_ids else set()

    async def record_operator_alert_findings(
        self,
        due_findings: list[ReconciliationFinding],
        *,
        operator_alert_account_id: int | None,
        find_repeat_hours: Callable[[int], Awaitable[int | None]],
        chain_key: str | None,
        problem_cleared_after: timedelta,
        forgotten_after: timedelta,
        reminder_slack: timedelta,
    ) -> tuple[bool, list[ReconciliationFinding]]:
        """Updates problem sightings under the recording lock and writes ``operator.alert`` events for newly opened or
        due-reminder problems. Returns ``(operator_account_found, recorded_findings)``."""
        # The API's workers, the watcher and the CLI all record: the read of the problems and their writes must not
        # interleave between them (2026-10-13).
        await self.repository.lock_operator_alert_recording()
        now = datetime.now(UTC)
        if (account_id := await self.account_service.find_operator_account_id(operator_alert_account_id)) is None:
            return False, []
        await self.repository.delete_operator_alert_problems_last_seen_before(now - forgotten_after)
        repeat_hours = await find_repeat_hours(account_id)
        problems_by_key = await self.repository.list_operator_alert_problems(
            [finding.problem_key for finding in due_findings]
        )
        recorded_findings: list[ReconciliationFinding] = []
        for finding in due_findings:
            is_reminder = False
            if (problem := problems_by_key.get(finding.problem_key)) is None:
                problem = await self.repository.insert_operator_alert_problem(finding.problem_key, seen_at=now)
                problems_by_key[finding.problem_key] = problem
            elif now - problem.last_seen_at > problem_cleared_after:
                # It cleared and came back: a new problem.
                problem.created_at = problem.last_seen_at = problem.last_alerted_at = now
            else:
                problem.last_seen_at = now
                # No Discord webhook, or one that repeats nothing.
                if not repeat_hours or (now - problem.last_alerted_at < timedelta(hours=repeat_hours) - reminder_slack):
                    continue
                problem.last_alerted_at = now
                is_reminder = True
            await self.record_account_event(
                None,
                account_id=account_id,
                event_type=AccountEventType.OPERATOR_ALERT,
                data={
                    "kind": finding.alert_kind,
                    "message": finding.message,
                    "problem_key": finding.problem_key,
                    "chain_id": chain_key,
                    "invoice_id": finding.invoice_id,
                    "first_seen_at": problem.created_at.isoformat(),
                    "is_reminder": is_reminder,
                },
            )
            recorded_findings.append(finding)
        return True, recorded_findings

    async def claim_account_events_for_webhooks(self, *, limit: int) -> tuple[int, list[ClaimedAccountEvent]]:
        """Webhook and Discord delivery (payments/account_webhooks): takes up to ``limit`` rows no webhook pass took
        yet, each for good, and answers how many it took and those of an account; each receiver kind picks the types
        it sends (the webhook invoice events, Discord those and ``operator.alert``)."""
        claimed_events = await self.repository.claim_account_events_for_webhooks(limit=limit)
        return len(claimed_events), [
            ClaimedAccountEvent(
                account_id=account_event.account_id,
                account_event_id=account_event.id,
                account_event_response=present_account_event(account_event),
                # The same rule in SQL: ``AccountEventRepository.list_account_events_page``.
                is_webhook_event=account_event.invoice_id is not None
                or account_event.event_type.startswith(WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE),
            )
            for account_event in claimed_events
            if account_event.account_id is not None
        ]

    async def change_payout_address(
        self,
        account_access: AccountAccess,
        *,
        payout_address: str,
        credential_json: dict[str, JsonValue],
        gateway_deposit_address_check: GatewayDepositAddressCheck,
    ) -> AccountSessionResponse:
        """``AccountService.change_payout_address`` plus its account event, one transaction; answers the session view."""
        previous_payout_address = await self.account_service.change_payout_address(
            account_access,
            payout_address=payout_address,
            credential_json=credential_json,
            gateway_deposit_address_check=gateway_deposit_address_check,
        )
        await self.record_account_event(
            None,
            account_id=account_access.account_id,
            event_type=AccountEventType.PAYOUT_ADDRESS_CHANGED,
            data={
                "previous_payout_address": previous_payout_address,
                "payout_address": account_access.payout_address,
            },
        )
        return self.account_service.account_preferences_service.present_account_session(account_access)

    async def enroll_passkey_by_link(
        self, token: SecretStr, *, credential_json: dict[str, JsonValue], label: str
    ) -> tuple[AccountAccess, SecretStr]:
        """``AccountPasskeyService.enroll_passkey`` plus its account event, one transaction."""
        account_access, session_token = await self.account_passkey_service.enroll_passkey(
            token, credential_json=credential_json, label=label
        )
        await self.record_account_event(
            None,
            account_id=account_access.account_id,
            event_type=AccountEventType.PASSKEY_ENROLLED_BY_LINK,
            data={},
        )
        return account_access, session_token

    async def add_passkey(
        self, account_access: AccountAccess, *, credential_json: dict[str, JsonValue], label: str
    ) -> AccountPasskeyResponse:
        """``AccountPasskeyService.add_passkey`` plus its account event, one transaction."""
        added_passkey = await self.account_passkey_service.add_passkey(
            account_access, credential_json=credential_json, label=label
        )
        await self.record_account_event(
            None,
            account_id=account_access.account_id,
            event_type=AccountEventType.PASSKEY_ADDED,
            data={},
        )
        return added_passkey

    async def delete_passkey(
        self, account_access: AccountAccess, *, account_passkey_public_id: str, credential_json: dict[str, JsonValue]
    ) -> None:
        """``AccountPasskeyService.delete_passkey`` plus its account event, one transaction."""
        await self.account_passkey_service.delete_passkey(
            account_access, account_passkey_public_id=account_passkey_public_id, credential_json=credential_json
        )
        await self.record_account_event(
            None,
            account_id=account_access.account_id,
            event_type=AccountEventType.PASSKEY_DELETED,
            data={},
        )
