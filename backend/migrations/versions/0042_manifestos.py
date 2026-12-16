"""Manifestos: printed sheets of samples filed together, and where they are kept

Revision ID: 0042
Revises: 0041

storage_places: where samples are kept, chosen from a list (a room or desk, or a box in one: parent_id);
manifestos: title, place_id (where the sleeve / box / bag is kept), notes, when printed, outdated (samples left it since);
manifesto_samples: its samples in order, one manifesto per sample (unique sample_id).
Comes after 0041 (bulk-missing branch): merge that first.
"""
from alembic import op
import sqlalchemy as sa

revision = '0042'
down_revision = '0041'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'storage_places',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('parent_id', sa.Integer, sa.ForeignKey('storage_places.id', ondelete='RESTRICT')),
        sa.UniqueConstraint('parent_id', 'name'),
    )
    op.create_index('ix_storage_places_parent_id', 'storage_places', ['parent_id'])
    op.create_table(
        'manifestos',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('place_id', sa.Integer, sa.ForeignKey('storage_places.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('notes', sa.Text),
        sa.Column('printed_at', sa.DateTime),
        sa.Column('outdated', sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column('created_by_id', sa.Integer, sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('created_at', sa.DateTime, server_default=sa.func.now()),
    )
    op.create_table(
        'manifesto_samples',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('manifesto_id', sa.Integer, sa.ForeignKey('manifestos.id', ondelete='CASCADE'), nullable=False),
        sa.Column('sample_id', sa.Integer, sa.ForeignKey('samples.id', ondelete='CASCADE'), nullable=False, unique=True),
        sa.Column('position', sa.Integer, nullable=False, server_default='0'),
    )
    op.create_index('ix_manifesto_samples_manifesto_id', 'manifesto_samples', ['manifesto_id'])
    op.create_index('ix_manifestos_place_id', 'manifestos', ['place_id'])


def downgrade() -> None:
    op.drop_table('manifesto_samples')
    op.drop_table('manifestos')
    op.drop_table('storage_places')
