"""Two webhook failure reasons say what is wrong: ``address_not_public`` and ``discord_message_invalid``. Stored rows
take the new names, since the API answers with them.

Revision ID: 0042
Revises: 0041
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "UPDATE account_webhook_deliveries SET last_failure_reason = CASE last_failure_reason "
        "WHEN 'refused_address' THEN 'address_not_public' ELSE 'discord_message_invalid' END "
        "WHERE last_failure_reason IN ('refused_address', 'discord_refused_message')"
    )


def downgrade() -> None:
    raise RuntimeError("forward only: fix forward with a new revision")
