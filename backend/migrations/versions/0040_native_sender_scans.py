"""Blocks the watcher still has to read to find who sent native coin (PLAN.md section 5, step 5).

- `native_sender_scans`: one row per watched deposit whose native balance rose, with the blocks not read yet. Money is
  credited before its sender is known, a tick reads a limited number of blocks, and a restarted watcher goes on here.
  A row goes with its invoice.

A new table nothing in the running release reads, so the step is additive.

Revision ID: 0040
Revises: 0039
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "native_sender_scans",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("chain_key", sa.String(length=32), nullable=False),
        sa.Column("invoice_id", sa.String(length=26), nullable=False),
        sa.Column("deposit_address", sa.String(length=42), nullable=False),
        sa.Column("is_stray", sa.Boolean(), nullable=False),
        sa.Column("next_block_number", sa.BigInteger(), nullable=False),
        sa.Column("last_block_number", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_native_sender_scans_chain_key", "native_sender_scans", ["chain_key"])
    op.create_index("ix_native_sender_scans_invoice_id", "native_sender_scans", ["invoice_id"])


def downgrade() -> None:
    raise RuntimeError("forward only: fix forward with a new revision")
