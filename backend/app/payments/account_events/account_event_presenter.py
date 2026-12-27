from app.payments.account_events.models import AccountEventResponse, StreamedAccountEvent
from app.payments.account_events.tables import AccountEvent


class AccountEventPresenter:
    """Presents a stored event as the API sends it, and as the stream's shared poller hands it to open streams."""

    def present_account_event(self, account_event: AccountEvent) -> AccountEventResponse:
        return AccountEventResponse(
            id=account_event.public_id,
            type=account_event.event_type,
            invoice_id=account_event.invoice_id,
            created_at=account_event.created_at,
            data=account_event.data,
        )

    def present_streamed_account_event(self, account_event: AccountEvent) -> StreamedAccountEvent:
        return StreamedAccountEvent(
            account_event_id=account_event.id,
            created_at=account_event.created_at,
            account_event_response=self.present_account_event(account_event),
        )
