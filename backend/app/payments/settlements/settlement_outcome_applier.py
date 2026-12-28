from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.settlements.models import SettlementOutcome


class SettlementOutcomeApplier(Protocol):
    """Applies an outcome to its invoice and records its events on the resolving transaction's session. The composition
    injects it into the settlement runner from the domains above this one (runner_service.py's docstring)."""

    async def __call__(self, session: AsyncSession, *, outcome: SettlementOutcome) -> None: ...
