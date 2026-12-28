"""Queries for payment_links; no decisions."""

from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.payment_links.tables import PaymentLink


class PaymentLinkRepository:
    def __init__(self, *, session: AsyncSession) -> None:
        self.session = session

    async def insert_payment_link(self, payment_link: PaymentLink) -> PaymentLink:
        self.session.add(payment_link)
        await self.session.flush()
        await self.session.refresh(payment_link)
        return payment_link

    async def find_payment_link(self, payment_link_id: str, *, lock: bool = False) -> PaymentLink | None:
        """``lock`` takes the row ``FOR UPDATE`` until the transaction ends: every payer's slot is counted and taken
        under it, so two payers can never both get the last one."""
        statement = select(PaymentLink).where(PaymentLink.id == payment_link_id)
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def list_account_payment_links_page(
        self, account_id: int, *, after: tuple[datetime, str] | None, limit: int
    ) -> list[PaymentLink]:
        """The account's links, newest first; ``after`` is the (created_at, id) of the last row of the previous page."""
        statement = (
            select(PaymentLink)
            .where(PaymentLink.account_id == account_id)
            .order_by(PaymentLink.created_at.desc(), PaymentLink.id.desc())
            .limit(limit)
        )
        if after is not None:
            statement = statement.where(tuple_(PaymentLink.created_at, PaymentLink.id) < tuple_(*after))
        return list(await self.session.scalars(statement))
