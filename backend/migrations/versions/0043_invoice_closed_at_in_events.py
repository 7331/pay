"""The Invoice resource says when it closed (`closed_at`), and `GET /invoices?paid_from=` reads by the time paid.

Stored events and webhook bodies carry the invoice as it was, so they get the field too: the closing time when the
invoice was closed by then, else null.

Revision ID: 0043
Revises: 0042
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_index(
        "ix_invoices_account_id_paid_at",
        "invoices",
        ["account_id", "paid_at"],
        postgresql_where=sa.text("paid_at IS NOT NULL"),
    )
    op.execute("""
        UPDATE account_events AS event
        SET data = jsonb_set(event.data, '{invoice,closed_at}', COALESCE((
            SELECT to_jsonb(to_char(invoice.closed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
            FROM invoices AS invoice
            WHERE invoice.id = event.data #>> '{invoice,id}' AND invoice.closed_at <= event.created_at + interval '1 minute'
        ), 'null'::jsonb))
        WHERE jsonb_typeof(event.data -> 'invoice') = 'object'
    """)
    op.execute("""
        UPDATE account_webhook_deliveries AS delivery
        SET body = jsonb_set(delivery.body::jsonb, '{data,invoice,closed_at}', COALESCE((
            SELECT to_jsonb(to_char(invoice.closed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
            FROM invoices AS invoice
            WHERE invoice.id = delivery.body::jsonb #>> '{data,invoice,id}'
                AND invoice.closed_at <= delivery.created_at + interval '1 minute'
        ), 'null'::jsonb))::text
        WHERE delivery.receiver_kind <> 'discord'
            AND jsonb_typeof(delivery.body::jsonb #> '{data,invoice}') = 'object'
    """)


def downgrade() -> None:
    raise RuntimeError("forward only: fix forward with a new revision")
