"""Which events the account webhook sends, and so which ones an API token may read on ``GET /events`` (PLAN.md section
8.3). ``operator.alert`` and ``account.*`` stay out, since they name the operator's problems or the account's addresses.
The rule is here in Python and in SQL, side by side so the two cannot drift apart."""

from sqlalchemy import ColumnElement, or_

from app.payments.account_events.tables import AccountEvent

# Every static deposit address event's type starts with it (PLAN.md section 17); the domain's enums reuse it.
DEPOSIT_ADDRESS_EVENT_PREFIX = "deposit_address."
# Event types the webhook sends though they name no invoice; a new kind of event joins by its type prefix here.
WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE: tuple[str, ...] = (DEPOSIT_ADDRESS_EVENT_PREFIX,)


class WebhookEventScope:
    """Decides which account events the account webhook sends and an API token may read: the same rule in Python and in
    SQL."""

    def is_webhook_event(self, *, invoice_id: str | None, event_type: str) -> bool:
        """The Python half: whether the webhook sends this event (``str.startswith`` of an empty tuple is False)."""
        return invoice_id is not None or event_type.startswith(WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE)

    def build_webhook_event_condition(self) -> ColumnElement[bool]:
        """The SQL half of ``is_webhook_event``, for a query on ``account_events`` (``autoescape``: ``_`` and ``%`` in a
        prefix match themselves, not any character)."""
        return or_(
            AccountEvent.invoice_id.is_not(None),
            *(
                AccountEvent.event_type.startswith(prefix, autoescape=True)
                for prefix in WEBHOOK_EVENT_TYPE_PREFIXES_WITHOUT_INVOICE
            ),
        )
