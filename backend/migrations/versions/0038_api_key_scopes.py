"""API keys: personal, scoped per topic, deleting apart

Revision ID: 0038
Revises: 0037

Two new columns on api_keys (backend/api_keys.py): scopes, a JSON object of
topic → "read" / "write" (a topic that isn't there: no access), and can_delete.
Every key so far belonged to an admin and could do everything, so each one
gets every topic at "write", admin included, and can delete: nothing that
works today stops working.
"""
from alembic import op
import sqlalchemy as sa

revision = '0038'
down_revision = '0037'
branch_labels = None
depends_on = None

# backend/api_keys.TOPICS as of this migration
TOPICS = ("samples", "approvals", "studies", "procedures", "calendar", "catalogue", "opportunities",
          "suggestions", "admin")

keys = sa.table("api_keys", sa.column("id", sa.Integer), sa.column("scopes", sa.JSON),
                sa.column("can_delete", sa.Boolean))


def upgrade() -> None:
    op.add_column('api_keys', sa.Column('scopes', sa.JSON(), nullable=True))
    op.add_column('api_keys', sa.Column('can_delete', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.execute(keys.update().values(scopes={t: "write" for t in TOPICS}, can_delete=True))
    with op.batch_alter_table('api_keys') as batch:
        batch.alter_column('scopes', existing_type=sa.JSON(), nullable=False)


def downgrade() -> None:
    op.drop_column('api_keys', 'can_delete')
    op.drop_column('api_keys', 'scopes')
