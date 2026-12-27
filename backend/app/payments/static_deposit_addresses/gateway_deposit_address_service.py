from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.invoices.service import is_invoice_deposit_address
from app.payments.static_deposit_addresses.repository import StaticDepositAddressRepository


class GatewayDepositAddressService:
    """The gateway's deposit address check (``GatewayDepositAddressCheck``): an invoice's deposit or a static one."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = StaticDepositAddressRepository(session=session)

    async def is_gateway_deposit_address(self, address: str) -> bool:
        return await is_invoice_deposit_address(
            self.session, address=address
        ) or await self.repository.exists_deposit_address(address)
