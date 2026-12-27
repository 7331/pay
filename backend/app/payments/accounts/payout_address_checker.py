from eth_utils import is_address, to_checksum_address
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.accounts.models import GatewayDepositAddressCheck
from app.shared.errors import InvalidInputError

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


class PayoutAddressChecker:
    """Checks a payout address at sign-up and on a payout address change: one money can be sent to, and never one of
    this gateway's own deposit addresses (PLAN.md section 17)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def normalize_payout_address(self, payout_address: str) -> str:
        if not is_address(payout_address) or to_checksum_address(payout_address) == ZERO_ADDRESS:
            raise InvalidInputError("payout_address: a 0x address money can be sent to is required")
        return to_checksum_address(payout_address)

    async def refuse_gateway_deposit_address(
        self, payout_address: str, *, gateway_deposit_address_check: GatewayDepositAddressCheck
    ) -> None:
        """A payout address is never one of this gateway's deposits (it would be swept back into itself)."""
        if await gateway_deposit_address_check(self.session).is_gateway_deposit_address(payout_address):
            raise InvalidInputError("payout_address: that is a deposit address of this gateway")
