"""How far the watcher has read each chain, and the blocks it still has to read for a sender."""

from sqlalchemy import BigInteger, Boolean, ForeignKey, Identity, String
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.postgres.base import Base, build_postgres_enum
from app.payments.chain_watcher.enums import CursorStream


class ChainCursor(Base):
    __tablename__ = "chain_cursors"

    chain_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    stream_name: Mapped[CursorStream] = mapped_column(
        build_postgres_enum(CursorStream, name="cursor_stream"), primary_key=True
    )
    last_block_number: Mapped[int] = mapped_column(BigInteger)


class NativeSenderScan(Base):
    """Blocks not read yet of one deposit whose native balance rose: the transaction that sent the coin is in one of them,
    or a contract sent it and it is in none."""

    __tablename__ = "native_sender_scans"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    chain_key: Mapped[str] = mapped_column(String(32), index=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"), index=True)
    deposit_address: Mapped[str] = mapped_column(String(42))
    # The native coin is not the one the invoice asked for.
    is_stray: Mapped[bool] = mapped_column(Boolean)
    next_block_number: Mapped[int] = mapped_column(BigInteger)
    last_block_number: Mapped[int] = mapped_column(BigInteger)
