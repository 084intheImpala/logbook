"""Calendar: equipment that can't be booked at weekends

Revision ID: 0028
Revises: 0027

equipment.weekends: off, no booking on it may touch a Saturday or Sunday.
On for all equipment but the Agilent B1500A, which isn't booked at weekends.
"""
from alembic import op
import sqlalchemy as sa

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('equipment') as batch:
        batch.add_column(sa.Column('weekends', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.execute("UPDATE equipment SET weekends = false WHERE name = 'Agilent B1500A'")


def downgrade() -> None:
    with op.batch_alter_table('equipment') as batch:
        batch.drop_column('weekends')
