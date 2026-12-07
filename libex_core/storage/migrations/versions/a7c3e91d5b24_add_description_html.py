"""add raw HTML twins of description and summary

Revision ID: a7c3e91d5b24
Revises: e4a9c7d25b81
Create Date: 2026-12-01

books.description_html, books.summary_html and series.description_html hold the
markup Audible sent, beside the stripped text the existing columns keep.
Nullable with no default, so existing rows stay NULL. Matches the hosted
chain's revision of the same change.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'a7c3e91d5b24'
down_revision: Union[str, Sequence[str], None] = 'e4a9c7d25b81'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('books') as batch_op:
        batch_op.add_column(sa.Column('description_html', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('summary_html', sa.Text(), nullable=True))
    with op.batch_alter_table('series') as batch_op:
        batch_op.add_column(sa.Column('description_html', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('series') as batch_op:
        batch_op.drop_column('description_html')
    with op.batch_alter_table('books') as batch_op:
        batch_op.drop_column('summary_html')
        batch_op.drop_column('description_html')
