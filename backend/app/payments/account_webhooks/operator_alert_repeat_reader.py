from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.account_webhooks.repository import AccountWebhookRepository


class OperatorAlertRepeatReader:
    """The operator account's alert repeat, for the watcher's operator alert recorder in its own transaction. Its own
    class, not a method of ``AccountDiscordWebhookService``: the recorder runs in the host's CLI too, and that service's
    constructor derives the token key it does not need."""

    def __init__(self, session: AsyncSession) -> None:
        self.repository = AccountWebhookRepository(session=session)

    async def find_operator_alert_repeat_hours(self, account_id: int) -> int | None:
        """None: no Discord webhook, or one Discord deleted, so alerts are not repeated."""
        return await self.repository.find_operator_alert_repeat_hours(account_id)
