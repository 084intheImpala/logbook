"""Bulk sets: boxes of bulk pieces in the Catalogue, their pieces, and membranes

Revision ID: 0039
Revises: 0038

A bulk set (bulk_sets) is a box of bulk pieces with its code, the material's
specs (as a substrate's), how many pieces it came with and the team whose box
it is (backend/bulk_sets.py). A piece taken out becomes a bulk sample
<code>-<n>: samples.bulk_set_id, bulk_piece_no, and in_box once it is put back
after being used. membrane_sources says where the membranes of an "Add
membranes" step came from: a bulk piece and how many (backend/membranes.py).
The "Add membranes" step type is made when first used, as Cut and Devices made.
"""
from alembic import op
import sqlalchemy as sa

revision = '0039'
down_revision = '0038'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'bulk_sets',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('code', sa.String(20), nullable=False, unique=True),
        sa.Column('material', sa.String(100), nullable=False),
        sa.Column('orientation', sa.String(50)),
        sa.Column('thickness_um', sa.Float()),
        sa.Column('polishing', sa.String(20)),
        sa.Column('size', sa.String(100)),
        sa.Column('supplier', sa.String(120)),
        sa.Column('batch_no', sa.String(100)),
        sa.Column('notes', sa.Text()),
        sa.Column('initial_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('received_on', sa.Date()),
        sa.Column('team_id', sa.Integer(), sa.ForeignKey('teams.id', ondelete='SET NULL'), index=True),
        sa.Column('created_by_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()),
    )
    with op.batch_alter_table('samples') as batch:
        batch.add_column(sa.Column('bulk_set_id', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('bulk_piece_no', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('in_box', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.create_foreign_key('fk_samples_bulk_set_id', 'bulk_sets', ['bulk_set_id'], ['id'], ondelete='SET NULL')
        batch.create_index('ix_samples_bulk_set_id', ['bulk_set_id'])
    op.create_table(
        'membrane_sources',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('step_id', sa.Integer(), sa.ForeignKey('process_steps.id', ondelete='CASCADE'), nullable=False,
                  index=True),
        sa.Column('source_sample_id', sa.Integer(), sa.ForeignKey('samples.id', ondelete='SET NULL'), index=True),
        sa.Column('count', sa.Integer(), nullable=False, server_default='1'),
    )


def downgrade() -> None:
    op.drop_table('membrane_sources')
    with op.batch_alter_table('samples') as batch:
        batch.drop_index('ix_samples_bulk_set_id')
        batch.drop_constraint('fk_samples_bulk_set_id', type_='foreignkey')
        batch.drop_column('in_box')
        batch.drop_column('bulk_piece_no')
        batch.drop_column('bulk_set_id')
    op.drop_table('bulk_sets')
