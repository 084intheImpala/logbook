"""Opportunities: who reviews them, which admins get the mailbox's forwards

Revision ID: 0030
Revises: 0029

users.reviews_opportunities: publishes and dismisses opportunities (any user,
chosen by an admin); users.forwards_mail: an admin who gets the e-mail the
logbook's inbox forwards. Both off: with nobody chosen, all admins do, as
before.
"""
from alembic import op
import sqlalchemy as sa

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users') as batch:
        batch.add_column(sa.Column('reviews_opportunities', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch.add_column(sa.Column('forwards_mail', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('users') as batch:
        batch.drop_column('forwards_mail')
        batch.drop_column('reviews_opportunities')
