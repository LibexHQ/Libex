"""add the series profile fields and the profile-fetched stamps

Revision ID: 7d0b8ad68d38
Revises: a7c3e91d5b24
Create Date: 2026-12-09

The same columns and indexes, under the same names, as the hosted chain's
7d0b8ad68d38, which says why each exists. Nullable with no default, so
existing rows stay NULL. The two indexes are partial and work on SQLite too.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '7d0b8ad68d38'
down_revision: Union[str, Sequence[str], None] = 'a7c3e91d5b24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = JSONB().with_variant(sa.JSON(none_as_null=True), 'sqlite')


def upgrade() -> None:
    with op.batch_alter_table('series') as batch_op:
        batch_op.add_column(sa.Column('authors', _JSON, nullable=True))
        batch_op.add_column(sa.Column('narrators', _JSON, nullable=True))
        batch_op.add_column(sa.Column('genres', _JSON, nullable=True))
        batch_op.add_column(sa.Column('rating', sa.Double(), nullable=True))
        batch_op.add_column(sa.Column('num_ratings', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('num_reviews', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('profile_checked_at', sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table('authors') as batch_op:
        batch_op.add_column(sa.Column('profile_checked_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        'ix_series_unfetched', 'series', ['asin', 'region'],
        postgresql_where=sa.text('profile_checked_at IS NULL'),
        sqlite_where=sa.text('profile_checked_at IS NULL'),
    )
    op.create_index(
        'ix_authors_profile_check', 'authors', ['profile_checked_at', 'asin', 'region'],
        postgresql_where=sa.text('asin IS NOT NULL'),
        sqlite_where=sa.text('asin IS NOT NULL'),
    )


def downgrade() -> None:
    op.drop_index('ix_authors_profile_check', table_name='authors')
    op.drop_index('ix_series_unfetched', table_name='series')
    with op.batch_alter_table('authors') as batch_op:
        batch_op.drop_column('profile_checked_at')
    with op.batch_alter_table('series') as batch_op:
        for name in ('profile_checked_at', 'num_reviews', 'num_ratings', 'rating', 'genres', 'narrators', 'authors'):
            batch_op.drop_column(name)
