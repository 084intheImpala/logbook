"""Bulk sets: where the box is (storage)

Revision ID: 0040
Revises: 0039

bulk_sets.storage: where the set's pieces are kept, as free text (e.g. "Box A, sleeve 010"), so a piece is
easy to find. Shown on the set's page and list, and on each piece's page.
"""
from alembic import op
import sqlalchemy as sa

revision = '0040'
down_revision = '0039'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('bulk_sets', sa.Column('storage', sa.String(200)))


def downgrade() -> None:
    with op.batch_alter_table('bulk_sets') as batch:
        batch.drop_column('storage')
