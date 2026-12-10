"""add the Goodreads rating, the sample URL and the preview flag to books

Revision ID: c5e8a2d94f16
Revises: 7d0b8ad68d38
Create Date: 2026-12-10

books.goodreads_ratings (jsonb, the object Audible sends), books.sample_url
and books.is_preview_enabled hold what the goodreads_ratings and sample
response groups carry. Audible sends is_preview_enabled on every product, so
NULL there means the row has not been fetched since these columns existed.

All columns are nullable with no default, so Postgres adds them as catalog
changes only: no rewrite and no scan. ADD COLUMN still takes ACCESS EXCLUSIVE
while it runs, so lock_timeout is set first, as in a7c3e91d5b24. IF NOT EXISTS
keeps a rerun harmless. Existing rows stay NULL.

One partial index serves the refresh walk, built CONCURRENTLY in an autocommit
block as 7d0b8ad68d38 does, an invalid leftover dropped first:
- ix_books_preview_unfetched (asin, region) WHERE is_preview_enabled IS NULL:
  the walk is a keyset over (asin, region) of the books never fetched since.
  The primary key has that order but would be read through every fetched row,
  so late batches would scan millions of entries to find fifty. This index
  starts the size of the table and shrinks as the walk proceeds. A book written
  from another entity's relationships also enters it until its own fetch, which
  is exactly the set the walk wants.
"""
import logging
from typing import Sequence, Union

from alembic import context, op
from sqlalchemy import text


revision: str = 'c5e8a2d94f16'
down_revision: Union[str, Sequence[str], None] = '7d0b8ad68d38'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BOOK_COLUMNS = (
    ('goodreads_ratings', 'JSONB'),
    ('sample_url', 'TEXT'),
    ('is_preview_enabled', 'BOOLEAN'),
)

INDEX = 'ix_books_preview_unfetched'
INDEX_TAIL = 'books (asin, region) WHERE is_preview_enabled IS NULL'

logger = logging.getLogger('alembic.runtime.migration')


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, kind in BOOK_COLUMNS:
        op.execute(f'ALTER TABLE books ADD COLUMN IF NOT EXISTS {name} {kind}')
    offline = context.is_offline_mode()
    with op.get_context().autocommit_block():
        if offline:
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {INDEX}')
        else:
            valid = op.get_bind().execute(
                text('SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)'),
                {'name': INDEX},
            ).scalar()
            if valid:
                logger.info('%s is already present, skipping', INDEX)
                return
            if valid is not None:
                logger.warning('dropping the invalid leftover %s from an interrupted build', INDEX)
                op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {INDEX}')
        op.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON {INDEX_TAIL}')


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {INDEX}')
    for name, _kind in reversed(BOOK_COLUMNS):
        op.execute(f'ALTER TABLE books DROP COLUMN IF EXISTS {name}')
