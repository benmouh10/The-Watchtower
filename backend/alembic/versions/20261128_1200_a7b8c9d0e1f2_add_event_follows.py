"""add event_follows

Durable store for ``POST /events/{id}/follow``. One row per (user, event) pair
makes a repeated follow idempotent and gives the ``followed_events`` push
category a table to fan out from. Both foreign keys cascade: deleting a user or
an event must not leave subscriptions pointing at nothing.

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-11-28 1200
"""
from typing import Sequence, Union

from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, None] = "f6a7b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS event_follows (
            id UUID NOT NULL PRIMARY KEY,
            user_id UUID NOT NULL,
            event_id UUID NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT fk_event_follows_user FOREIGN KEY (user_id)
                REFERENCES users(id) ON DELETE CASCADE,
            CONSTRAINT fk_event_follows_event FOREIGN KEY (event_id)
                REFERENCES events(id) ON DELETE CASCADE,
            CONSTRAINT uq_event_follow_user_event UNIQUE (user_id, event_id)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_event_follows_user_id ON event_follows (user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_event_follows_event_id ON event_follows (event_id)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_event_follows_event_id")
    op.execute("DROP INDEX IF EXISTS ix_event_follows_user_id")
    op.execute("DROP TABLE IF EXISTS event_follows")
