"""Where a loose sample is kept (one not filed with a manifesto); a manifesto whose title changed since printed

Revision ID: 0044
Revises: 0043

samples.place_id: a place from the list (storage_places), set on the sample's page. A sample filed with a
manifesto is kept where the manifesto is; filing it clears this.
manifestos.changed: its title changed since it was printed (the samples on the paper are still right).
"""
from alembic import op
import sqlalchemy as sa

revision = '0044'
down_revision = '0043'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('samples') as batch:
        batch.add_column(sa.Column('place_id', sa.Integer, sa.ForeignKey('storage_places.id', ondelete='RESTRICT',
                                                                         name='fk_samples_place_id')))
        batch.create_index('ix_samples_place_id', ['place_id'])
    op.add_column('manifestos', sa.Column('changed', sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('manifestos') as batch:
        batch.drop_column('changed')
    with op.batch_alter_table('samples') as batch:
        batch.drop_index('ix_samples_place_id')
        batch.drop_constraint('fk_samples_place_id', type_='foreignkey')
        batch.drop_column('place_id')
