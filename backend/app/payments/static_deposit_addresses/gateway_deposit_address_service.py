from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.invoices.invoice_deposit_address_service import InvoiceDepositAddressService
from app.payments.static_deposit_addresses.repository import StaticDepositAddressRepository


class GatewayDepositAddressService:
    """The gateway's deposit address check (``GatewayDepositAddressCheck``): an invoice's deposit or a static one."""

    def __init__(self, session: AsyncSession) -> None:
        self.invoice_deposit_address_service = InvoiceDepositAddressService(session)
        self.repository = StaticDepositAddressRepository(session=session)

    async def is_gateway_deposit_address(self, address: str) -> bool:
        return await self.invoice_deposit_address_service.is_invoice_deposit_address(
            address
        ) or await self.repository.exists_deposit_address(address)
