"""A schedule priced in a coin keeps the coin's symbol as its network spells it. Schedules were stored in capitals, so
one priced in USDC.e said USDC.E while its invoices said USDC.e, the only listed coin with a small letter.

Revision ID: 0041
Revises: 0040
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "UPDATE invoice_schedules SET currency = 'USDC.e', assets = array_replace(assets, 'USDC.E', 'USDC.e') "
        "WHERE currency = 'USDC.E'"
    )


def downgrade() -> None:
    raise RuntimeError("forward only: fix forward with a new revision")
