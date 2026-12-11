"""What each person's weekly opportunities e-mail brings

Revision ID: 0035
Revises: 0034

Two new columns on users, comma-separated keys of the fixed lists in models.py
(none = everything): digest_fields (OPPORTUNITY_FIELDS) and digest_audience
(OPPORTUNITY_AUDIENCES). backend/opportunities.wanted decides per reader.
"""
from alembic import op
import sqlalchemy as sa

revision = '0035'
down_revision = '0034'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('users', sa.Column('digest_fields', sa.String(300), nullable=True))
    op.add_column('users', sa.Column('digest_audience', sa.String(100), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'digest_audience')
    op.drop_column('users', 'digest_fields')
