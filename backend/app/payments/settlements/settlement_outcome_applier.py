from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.settlements.models import OperationValue


class SettlementOutcomeApplier(Protocol):
    """Applies an operation that just reached ``final``, ``failed``, ``needs_owner`` or ``waiting_for_float`` to its
    invoice and records its events on the resolving transaction's session. The composition injects it into the
    settlement runner from the domains above this one."""

    async def __call__(self, session: AsyncSession, *, operation: OperationValue) -> None: ...
