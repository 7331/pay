from app.payments.account_webhooks.models import AccountWebhookDeliveryResponse
from app.payments.account_webhooks.tables import AccountWebhookDelivery


class AccountWebhookDeliveryPresenter:
    """A delivery as its account's settings show it: a webhook's or a Discord message's."""

    def present_delivery(self, delivery: AccountWebhookDelivery) -> AccountWebhookDeliveryResponse:
        return AccountWebhookDeliveryResponse(
            id=delivery.public_id,
            webhook_id=delivery.webhook_message_id,
            event_type=delivery.event_type,
            status=delivery.status,
            attempt_count=delivery.attempt_count,
            next_attempt_at=delivery.next_attempt_at,
            last_response_status=delivery.last_response_status,
            last_failure_reason=delivery.last_failure_reason,
            created_at=delivery.created_at,
        )
