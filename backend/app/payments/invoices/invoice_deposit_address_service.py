from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.invoices.repository import InvoiceRepository


class InvoiceDepositAddressService:
    """Answers whether an address is an invoice's deposit: half of the gateway's deposit address check
    (``GatewayDepositAddressCheck``)."""

    def __init__(self, session: AsyncSession) -> None:
        self.repository = InvoiceRepository(session=session)

    async def is_invoice_deposit_address(self, address: str) -> bool:
        return await self.repository.exists_deposit_address(address)
