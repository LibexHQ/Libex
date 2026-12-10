"""add the Goodreads rating, the sample URL and the preview flag to books

Revision ID: c5e8a2d94f16
Revises: 7d0b8ad68d38
Create Date: 2026-12-10

The same columns and index, under the same names, as the hosted chain's
c5e8a2d94f16, which says why each exists. Nullable with no default, so
existing rows stay NULL. The index is partial and works on SQLite too.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision: str = 'c5e8a2d94f16'
down_revision: Union[str, Sequence[str], None] = '7d0b8ad68d38'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = JSONB().with_variant(sa.JSON(none_as_null=True), 'sqlite')


def upgrade() -> None:
    with op.batch_alter_table('books') as batch_op:
        batch_op.add_column(sa.Column('goodreads_ratings', _JSON, nullable=True))
        batch_op.add_column(sa.Column('sample_url', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('is_preview_enabled', sa.Boolean(), nullable=True))
    op.create_index(
        'ix_books_preview_unfetched', 'books', ['asin', 'region'],
        postgresql_where=sa.text('is_preview_enabled IS NULL'),
        sqlite_where=sa.text('is_preview_enabled IS NULL'),
    )


def downgrade() -> None:
    op.drop_index('ix_books_preview_unfetched', table_name='books')
    with op.batch_alter_table('books') as batch_op:
        for name in ('is_preview_enabled', 'sample_url', 'goodreads_ratings'):
            batch_op.drop_column(name)
