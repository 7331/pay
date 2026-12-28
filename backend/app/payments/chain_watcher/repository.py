"""Queries for chain_cursors and native_sender_scans; no decisions."""

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.payments.chain_watcher.models import NativeScanRange
from app.payments.chain_watcher.tables import ChainCursor, CursorStream, NativeSenderScan


class ChainWatcherRepository:
    def __init__(self, *, session: AsyncSession) -> None:
        self.session = session

    async def read_cursors(self, chain_key: str) -> dict[CursorStream, int]:
        rows = await self.session.scalars(select(ChainCursor).where(ChainCursor.chain_key == chain_key))
        return {row.stream_name: row.last_block_number for row in rows}

    async def write_cursor(self, chain_key: str, *, stream_name: CursorStream, last_block_number: int) -> None:
        """A cursor only moves forward: blocks behind it that are read again leave it where it is."""
        statement = insert(ChainCursor).values(
            chain_key=chain_key, stream_name=stream_name, last_block_number=last_block_number
        )
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=[ChainCursor.chain_key, ChainCursor.stream_name],
                set_={
                    "last_block_number": func.greatest(
                        ChainCursor.last_block_number, statement.excluded.last_block_number
                    )
                },
            )
        )

    async def list_native_scan_ranges(self, chain_key: str) -> list[NativeScanRange]:
        """The blocks earlier ticks left unread, oldest range first."""
        rows = await self.session.scalars(
            select(NativeSenderScan).where(NativeSenderScan.chain_key == chain_key).order_by(NativeSenderScan.id)
        )
        return [
            NativeScanRange(
                invoice_id=row.invoice_id,
                deposit_address=row.deposit_address,
                is_stray=row.is_stray,
                next_block_number=row.next_block_number,
                last_block_number=row.last_block_number,
            )
            for row in rows
        ]

    async def replace_native_scan_ranges(self, chain_key: str, *, ranges: list[NativeScanRange]) -> None:
        await self.session.execute(delete(NativeSenderScan).where(NativeSenderScan.chain_key == chain_key))
        self.session.add_all(NativeSenderScan(chain_key=chain_key, **scan_range.model_dump()) for scan_range in ranges)
