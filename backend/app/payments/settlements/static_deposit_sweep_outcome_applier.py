from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.settlements.models import StaticDepositSweepOutcome


class StaticDepositSweepOutcomeApplier(Protocol):
    """Applies a static deposit sweep's outcome to its address (PLAN.md section 17) and records its events on the
    resolving transaction's session. The composition injects it into the settlement runner from the domains above this
    one (runner_service.py's docstring)."""

    async def __call__(self, session: AsyncSession, *, outcome: StaticDepositSweepOutcome) -> None: ...
