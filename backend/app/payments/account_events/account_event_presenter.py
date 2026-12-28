from app.payments.account_events.models import AccountEventResponse
from app.payments.account_events.tables import AccountEvent


class AccountEventPresenter:
    """Presents a stored event as the API, the stream and the webhooks send it."""

    def present_account_event(self, account_event: AccountEvent) -> AccountEventResponse:
        return AccountEventResponse(
            id=account_event.public_id,
            type=account_event.event_type,
            invoice_id=account_event.invoice_id,
            created_at=account_event.created_at,
            data=account_event.data,
        )
