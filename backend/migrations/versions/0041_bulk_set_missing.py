"""Bulk sets: pieces missing from the box (missing_count), and sets whose count isn't known (count_known)

Revision ID: 0041
Revises: 0040

bulk_sets.missing_count: pieces the set came with that are neither in the box nor in the logbook (lost, or
taken without being recorded). In the box = initial_count − pieces out − missing_count.
bulk_sets.count_known false: how many pieces the set came with isn't known (no delivery sheet); initial_count is
then the pieces seen, and the pages show "1 of ?".
"""
from alembic import op
import sqlalchemy as sa

revision = '0041'
down_revision = '0040'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('bulk_sets', sa.Column('missing_count', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('bulk_sets', sa.Column('count_known', sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table('bulk_sets') as batch:
        batch.drop_column('missing_count')
        batch.drop_column('count_known')
