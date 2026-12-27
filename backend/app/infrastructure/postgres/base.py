"""Declarative base, plus ``BaseUnits``.

The base adds only the audit timestamps; each model declares its own primary key.
"""

from datetime import datetime
from decimal import Decimal
from typing import override

from sqlalchemy import DateTime, Dialect, Numeric, TypeDecorator, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class BaseUnits(TypeDecorator[int]):
    """An asset amount in base units: ``numeric(78,0)`` (any uint256) in Postgres, ``int`` in Python, never a float."""

    impl = Numeric(78, 0)
    cache_ok = True

    @override
    def process_bind_param(self, value: int | None, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(value)

    @override
    def process_result_value(self, value: Decimal | None, dialect: Dialect) -> int | None:
        return None if value is None else int(value)


class Base(DeclarativeBase):
    __abstract__ = True

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
