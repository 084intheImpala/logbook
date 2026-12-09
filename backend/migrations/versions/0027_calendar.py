"""Calendar: equipment and the time people book on it

Revision ID: 0027
Revises: 0026

New tables equipment (the machines people book: name, where, notes, colour on
the calendar, who looks after it, active), bookings (equipment, who, from, to,
what for) and booking_samples (the samples a booking is for).

The equipment list starts with the one machine booked so far, the Agilent
B1500A; admins add the rest (Admin → Equipment for the calendar).
"""
from alembic import op
import sqlalchemy as sa

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None

_NOW = sa.text('(CURRENT_TIMESTAMP)')
# Same palette as backend/bookings.py COLOURS
_COLOURS = ['#2563eb', '#16a34a', '#d97706', '#dc2626', '#7c3aed', '#0891b2', '#db2777', '#65a30d']


def upgrade() -> None:
    equipment = op.create_table(
        'equipment',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(200), nullable=False, unique=True),
        sa.Column('location', sa.String(120), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('colour', sa.String(7), nullable=True),
        sa.Column('responsible_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('active', sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=_NOW, nullable=False),
    )
    op.create_table(
        'bookings',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('equipment_id', sa.Integer(), sa.ForeignKey('equipment.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('start', sa.DateTime(), nullable=False),
        sa.Column('end', sa.DateTime(), nullable=False),
        sa.Column('purpose', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=_NOW, nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=_NOW, nullable=True),
    )
    op.create_index('ix_bookings_equipment_id', 'bookings', ['equipment_id'])
    op.create_index('ix_bookings_user_id', 'bookings', ['user_id'])
    op.create_index('ix_bookings_start', 'bookings', ['start'])
    op.create_table(
        'booking_samples',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('booking_id', sa.Integer(), sa.ForeignKey('bookings.id', ondelete='CASCADE'), nullable=False),
        sa.Column('sample_id', sa.Integer(), sa.ForeignKey('samples.id', ondelete='CASCADE'), nullable=False),
        sa.UniqueConstraint('booking_id', 'sample_id'),
    )
    op.create_index('ix_booking_samples_booking_id', 'booking_samples', ['booking_id'])
    op.create_index('ix_booking_samples_sample_id', 'booking_samples', ['sample_id'])

    op.bulk_insert(equipment, [{'name': 'Agilent B1500A', 'colour': _COLOURS[0]}])


def downgrade() -> None:
    op.drop_table('booking_samples')
    op.drop_table('bookings')
    op.drop_table('equipment')
