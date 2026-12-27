from app.payments.account_webhooks.enums import AccountWebhookFailureReason


class ReceiverAddressRefusedError(Exception):
    def __init__(self, reason: AccountWebhookFailureReason) -> None:
        self.reason = reason
        super().__init__(reason.value)
