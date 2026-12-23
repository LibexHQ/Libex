"""index the unsold books' titles for the stored fill

Revision ID: 0f6d3b8c2a54
Revises: c5e8a2d94f16
Create Date: 2026-12-23

A partial trigram index over the folded title and subtitle of the books Audible
still lists but no longer sells (product_state = 'NOT_AVAILABLE_FOR_PURCHASE'),
which is the only set the stored fill reads. It has the operator class of
ix_books_fold_title_gin, over the same text after NFKC (normalize is
immutable), and holds about 4% of the rows, so it costs a fraction of that
index. The fill's title query repeats the predicate and the expression
character for character, or the planner will not use it.

normalize() raises on a server whose encoding is not UTF8, so there the index
is not built, and the fill skips itself.

Built CONCURRENTLY in an autocommit block, for the reasons c4f7a2e9d1b3 gives:
the build waits for older transactions instead of holding a lock that blocks
readers of books, and there is deliberately no lock_timeout on it. An
interrupted build leaves an INVALID index that IF NOT EXISTS would take for a
good one, so an invalid leftover is dropped first and a rerun succeeds.

The index calls public.libex_fold, which e6a1d4f93b27 creates.
"""
import logging
import time
from typing import Sequence, Union

from alembic import context, op
from sqlalchemy import text


revision: str = '0f6d3b8c2a54'
down_revision: Union[str, Sequence[str], None] = 'c5e8a2d94f16'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NAME = 'ix_books_unsold_fold_title_gin'
TAIL = (
    "books USING gin (public.libex_fold(normalize(title || ' ' || coalesce(subtitle, ''), NFKC)) public.gin_trgm_ops) "
    "WHERE product_state = 'NOT_AVAILABLE_FOR_PURCHASE'"
)

logger = logging.getLogger('alembic.runtime.migration')


def upgrade() -> None:
    offline = context.is_offline_mode()
    if not offline and op.get_bind().execute(text("SELECT current_setting('server_encoding')")).scalar() != 'UTF8':
        logger.warning('%s is not built: the server encoding is not UTF8', NAME)
        return
    with op.get_context().autocommit_block():
        # Offline there is no database to ask, so the drop is unconditional.
        if offline or op.get_bind().execute(
            text('SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(:name) AND NOT indisvalid'),
            {'name': NAME},
        ).first():
            if not offline:
                logger.warning('dropping the invalid leftover %s from an interrupted build', NAME)
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {NAME}')
        if not offline:
            logger.info('building %s on books', NAME)
        started = time.monotonic()
        op.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {NAME} ON {TAIL}')
        if not offline:
            logger.info('built %s in %.1fs', NAME, time.monotonic() - started)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {NAME}')
