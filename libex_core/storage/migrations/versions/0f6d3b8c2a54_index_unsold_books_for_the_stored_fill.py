"""index the unsold books' titles for the stored fill

Revision ID: 0f6d3b8c2a54
Revises: c5e8a2d94f16
Create Date: 2026-12-23

The same index, under the same name and definition, as the hosted chain's
0f6d3b8c2a54, which says why it exists: a partial trigram index over the folded
title and subtitle, after NFKC, of the books with product_state
NOT_AVAILABLE_FOR_PURCHASE.
Postgres only: the revision does nothing on SQLite, which has neither trigram
indexes nor the function.

This chain runs in one transaction under an advisory lock, so the build cannot
be CONCURRENTLY: it takes a SHARE lock on books for its length, and reads carry
on while writes wait. The index calls public.libex_fold, which c8d2a5e71f39
creates or checks.
"""
from typing import Sequence, Union

from alembic import op


revision: str = '0f6d3b8c2a54'
down_revision: Union[str, Sequence[str], None] = 'c5e8a2d94f16'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NAME = 'ix_books_unsold_fold_title_gin'
TAIL = (
    "books USING gin (public.libex_fold(normalize(title || ' ' || coalesce(subtitle, ''), NFKC)) public.gin_trgm_ops) "
    "WHERE product_state = 'NOT_AVAILABLE_FOR_PURCHASE'"
)


def upgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return
    op.execute(f'CREATE INDEX IF NOT EXISTS {NAME} ON {TAIL}')


def downgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return
    op.execute(f'DROP INDEX IF EXISTS {NAME}')
