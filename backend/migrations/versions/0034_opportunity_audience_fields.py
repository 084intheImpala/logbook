"""Opportunities: who they are for (audience) and their fields

Revision ID: 0034
Revises: 0033

Two new columns on opportunities, comma-separated keys of the fixed lists in
models.py: audience (OPPORTUNITY_AUDIENCES: students, researchers, PIs) and
fields (OPPORTUNITY_FIELDS: semiconductors, accelerators, medical physics…).
The Opportunities page filters on them, like the kind.
"""
from alembic import op
import sqlalchemy as sa

revision = '0034'
down_revision = '0033'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('opportunities', sa.Column('audience', sa.String(100), nullable=True))
    op.add_column('opportunities', sa.Column('fields', sa.String(300), nullable=True))


def downgrade() -> None:
    op.drop_column('opportunities', 'fields')
    op.drop_column('opportunities', 'audience')
