"""add the series profile fields and the profile-fetched stamps

Revision ID: 7d0b8ad68d38
Revises: a7c3e91d5b24
Create Date: 2026-12-09

series gains authors, narrators and genres (jsonb lists), rating, num_ratings
and num_reviews, which a series' own record carries; series and authors gain
profile_checked_at, stamped when that entity's own Audible record was fetched.
A NULL description cannot tell never fetched from Audible has none, so the
stamp is what a refresh walk reads to find what was never fetched.

All columns are nullable with no default, so Postgres adds them as catalog
changes only: no rewrite and no scan. ADD COLUMN still takes ACCESS EXCLUSIVE
while it runs, so lock_timeout is set first, as in a7c3e91d5b24. IF NOT EXISTS
keeps a rerun harmless. Existing rows stay NULL.

Two partial indexes serve the walks, each built CONCURRENTLY in an autocommit
block as d9b4f2a67c15 does, an invalid leftover dropped first:
- ix_series_unfetched (asin, region) WHERE profile_checked_at IS NULL: the walk
  is a keyset over (asin, region) of the never-fetched series. The primary key
  has that order but would be read through every fetched row; this one shrinks
  as the walk proceeds.
- ix_authors_profile_check (profile_checked_at, asin, region) WHERE asin IS NOT
  NULL: the walk selects distinct (asin, region) where the stamp is NULL or
  older than the re-check cutoff. Both predicates are ranges on the leading
  column, and the index carries the selected columns. It cannot be a partial on
  the stamp, as the cutoff moves.
"""
import logging
from typing import Sequence, Union

from alembic import context, op
from sqlalchemy import text


revision: str = '7d0b8ad68d38'
down_revision: Union[str, Sequence[str], None] = 'a7c3e91d5b24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SERIES_COLUMNS = (
    ('authors', 'JSONB'),
    ('narrators', 'JSONB'),
    ('genres', 'JSONB'),
    ('rating', 'DOUBLE PRECISION'),
    ('num_ratings', 'INTEGER'),
    ('num_reviews', 'INTEGER'),
    ('profile_checked_at', 'TIMESTAMP WITH TIME ZONE'),
)

INDEXES = (
    ('ix_series_unfetched', 'series (asin, region) WHERE profile_checked_at IS NULL'),
    ('ix_authors_profile_check', 'authors (profile_checked_at, asin, region) WHERE asin IS NOT NULL'),
)

logger = logging.getLogger('alembic.runtime.migration')


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, kind in SERIES_COLUMNS:
        op.execute(f'ALTER TABLE series ADD COLUMN IF NOT EXISTS {name} {kind}')
    op.execute('ALTER TABLE authors ADD COLUMN IF NOT EXISTS profile_checked_at TIMESTAMP WITH TIME ZONE')
    offline = context.is_offline_mode()
    with op.get_context().autocommit_block():
        for name, tail in INDEXES:
            if offline:
                op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {name}')
            else:
                valid = op.get_bind().execute(
                    text('SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)'),
                    {'name': name},
                ).scalar()
                if valid:
                    logger.info('%s is already present, skipping', name)
                    continue
                if valid is not None:
                    logger.warning('dropping the invalid leftover %s from an interrupted build', name)
                    op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {name}')
            op.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {tail}')


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _tail in INDEXES:
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {name}')
    op.execute('ALTER TABLE authors DROP COLUMN IF EXISTS profile_checked_at')
    for name, _kind in reversed(SERIES_COLUMNS):
        op.execute(f'ALTER TABLE series DROP COLUMN IF EXISTS {name}')
