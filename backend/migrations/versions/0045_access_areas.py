"""Access areas: accounts limited to some parts of the logbook, and requests for more

Revision ID: 0045
Revises: 0043

users.access: the parts a person may use (comma-separated: lab, calendar,
opportunities); every existing account keeps all three. area_requests: someone
asking for more, decided by admins and their team's coordinators (backend/access.py).

0044 is on another branch (manifesto-titles): when both are on main, this one
revises 0044 instead.
"""
from alembic import op
import sqlalchemy as sa

revision = '0045'
down_revision = '0043'
branch_labels = None
depends_on = None

ALL = "lab,calendar,opportunities"


def upgrade() -> None:
    op.add_column('users', sa.Column('access', sa.String(100), nullable=False, server_default=ALL))
    op.create_table(
        'area_requests',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('user_id', sa.Integer, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('areas', sa.String(100), nullable=False),
        sa.Column('message', sa.Text),
        sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
        sa.Column('created_at', sa.DateTime, server_default=sa.func.now()),
        sa.Column('decided_by_id', sa.Integer, sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('decided_at', sa.DateTime),
        sa.Column('note', sa.Text),
    )


def downgrade() -> None:
    op.drop_table('area_requests')
    op.drop_column('users', 'access')
