"""btree indexes for sorting books

Revision ID: d9b4f2a67c15
Revises: e6a1d4f93b27
Create Date: 2026-12-01

A /db/book request sorted by any field had no index to read the order from: the
trigram indexes cannot produce one, so every match was fetched and sorted before
the first page came back (9s for a genre-filtered title sort on a 3M-row table).
A btree lets the planner walk the order and stop at the page size.

Each sortable column gets two shapes, because the two request shapes filter
differently: (region, col, asin) for a request inside a region, and a partial
(col, asin) WHERE is_primary for one without a region. title and updated_at are
NOT NULL, so one index serves both directions. The other five columns are
nullable and sort NULLS LAST both ways, which an ascending index serves forwards
and nothing serves backwards, so each also gets a DESC NULLS LAST twin. That is
24 indexes. The sort columns and their nullability match
libex_core.storage.sorting; a test holds this list equal to the models' set.

Each is built CONCURRENTLY in an autocommit block, for the reasons c4f7a2e9d1b3
gives, with no lock_timeout. An interrupted build leaves an INVALID index that
IF NOT EXISTS would take for a good one, so an invalid leftover is dropped
first. Applying the same DDL out of band ahead of the deploy is safe; the build
here then finds each index valid and leaves it alone.
"""
import logging
import time
from typing import Sequence, Union

from alembic import context, op
from sqlalchemy import text


revision: str = 'd9b4f2a67c15'
down_revision: Union[str, Sequence[str], None] = 'e6a1d4f93b27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (column, nullable)
SORT_COLUMNS = (
    ('title', False),
    ('updated_at', False),
    ('release_date', True),
    ('rating', True),
    ('length_minutes', True),
    ('language', True),
    ('publisher', True),
)


def _indexes() -> tuple[tuple[str, str], ...]:
    """(name, what follows "ON books ") for every index."""
    built = []
    for column, nullable in SORT_COLUMNS:
        for suffix, key in (('', column), ('_desc', f'{column} DESC NULLS LAST')):
            if suffix and not nullable:
                continue
            built.append((f'ix_books_region_{column}{suffix}', f'(region, {key}, asin)'))
            built.append((f'ix_books_primary_{column}{suffix}', f'({key}, asin) WHERE is_primary'))
    return tuple(built)


INDEXES = _indexes()

logger = logging.getLogger('alembic.runtime.migration')


def upgrade() -> None:
    offline = context.is_offline_mode()
    with op.get_context().autocommit_block():
        for name, tail in INDEXES:
            # Offline there is no database to ask, so the drop is unconditional.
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
            if not offline:
                logger.info('building %s on books', name)
            started = time.monotonic()
            op.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON books {tail}')
            if not offline:
                logger.info('built %s in %.1fs', name, time.monotonic() - started)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _tail in INDEXES:
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {name}')
