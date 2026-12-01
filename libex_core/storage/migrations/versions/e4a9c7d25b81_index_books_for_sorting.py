"""btree indexes for sorting books

Revision ID: e4a9c7d25b81
Revises: c8d2a5e71f39
Create Date: 2026-12-01

The same indexes, under the same names and definitions, as the hosted chain's
d9b4f2a67c15 (the chains must build one schema); that revision says why each
exists. Postgres only: the revision does nothing on SQLite.

This chain runs in one transaction, so the builds cannot be CONCURRENTLY: each
CREATE INDEX takes a SHARE lock on books for the length of the build, and reads
carry on while writes wait. Nothing here uses CASCADE.
"""
from typing import Sequence, Union

from alembic import op


revision: str = 'e4a9c7d25b81'
down_revision: Union[str, Sequence[str], None] = 'c8d2a5e71f39'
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


def upgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return
    for name, tail in INDEXES:
        op.execute(f'CREATE INDEX IF NOT EXISTS {name} ON books {tail}')


def downgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return
    for name, _tail in INDEXES:
        op.execute(f'DROP INDEX IF EXISTS {name}')
