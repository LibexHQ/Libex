"""add raw HTML twins of description and summary

Revision ID: a7c3e91d5b24
Revises: d9b4f2a67c15
Create Date: 2026-12-01

books.description_html, books.summary_html and series.description_html hold the
markup Audible sent, beside the stripped text the existing columns keep.

The columns are nullable with no default, so Postgres adds them as catalog
changes only: no table rewrite and no scan. ADD COLUMN still takes ACCESS
EXCLUSIVE while it runs, so lock_timeout is set first, as in b7e2d94c1a68. If a
long-held lock keeps it from starting, the revision fails after 5s rather than
queueing every writer behind it, and the container restarts and retries.
IF NOT EXISTS keeps a rerun harmless. Existing rows stay NULL.
"""
from typing import Sequence, Union

from alembic import op


revision: str = 'a7c3e91d5b24'
down_revision: Union[str, Sequence[str], None] = 'd9b4f2a67c15'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute('ALTER TABLE books ADD COLUMN IF NOT EXISTS description_html TEXT')
    op.execute('ALTER TABLE books ADD COLUMN IF NOT EXISTS summary_html TEXT')
    op.execute('ALTER TABLE series ADD COLUMN IF NOT EXISTS description_html TEXT')


def downgrade() -> None:
    op.execute('ALTER TABLE series DROP COLUMN IF EXISTS description_html')
    op.execute('ALTER TABLE books DROP COLUMN IF EXISTS summary_html')
    op.execute('ALTER TABLE books DROP COLUMN IF EXISTS description_html')
