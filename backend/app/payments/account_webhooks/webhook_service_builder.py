from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.account_webhooks.service import AccountWebhookService
from app.payments.chains.service import ChainsService


class AccountWebhookServiceBuilder:
    """Makes the webhook service on a session with the process's settings: the invoices domain, below this one, gets
    ``build_account_webhook_service`` as its ``InvoiceCallbackURLCheck``."""

    def __init__(
        self,
        *,
        public_base_url: str,
        chains_service: ChainsService,
        invoice_salt_seed: SecretStr,
        allow_private_hosts: bool,
    ) -> None:
        self.public_base_url = public_base_url
        self.chains_service = chains_service
        self.invoice_salt_seed = invoice_salt_seed
        self.allow_private_hosts = allow_private_hosts

    def build_account_webhook_service(self, session: AsyncSession) -> AccountWebhookService:
        return AccountWebhookService(
            session,
            public_base_url=self.public_base_url,
            chains_service=self.chains_service,
            invoice_salt_seed=self.invoice_salt_seed,
            allow_private_hosts=self.allow_private_hosts,
        )
