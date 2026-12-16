"""A bulk set's box is kept in a place from the list
Revision ID: 0045
Revises: 0044
bulk_sets.place_id: a place (storage_places), as for manifestos and loose samples. bulk_sets.storage stays, now
where in that place (e.g. "sleeve 010"); the sets' existing text is left there, to be moved to places by hand.
"""
from alembic import op
import sqlalchemy as sa

revision = '0045'
down_revision = '0044'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('bulk_sets') as batch:
        batch.add_column(sa.Column('place_id', sa.Integer, nullable=True))
        batch.create_foreign_key('fk_bulk_sets_place_id', 'storage_places', ['place_id'], ['id'], ondelete='RESTRICT')
        batch.create_index('ix_bulk_sets_place_id', ['place_id'])


def downgrade() -> None:
    with op.batch_alter_table('bulk_sets') as batch:
        batch.drop_index('ix_bulk_sets_place_id')
        batch.drop_constraint('fk_bulk_sets_place_id', type_='foreignkey')
        batch.drop_column('place_id')
