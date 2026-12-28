from app.payments.invoices.enums import InvoiceCreationChannel


class CreationChannelFactsService:
    """Answers which limits the channel an invoice was asked for through falls under."""

    def is_capped_per_account(self, creation_channel: InvoiceCreationChannel) -> bool:
        """An account's own server or its schedule: counted against the account's open invoices, not a network's."""
        return creation_channel in {InvoiceCreationChannel.API_TOKEN, InvoiceCreationChannel.SCHEDULE}
