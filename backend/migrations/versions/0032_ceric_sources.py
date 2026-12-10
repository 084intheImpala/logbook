"""Opportunities: CERIC-ERIC as a source

Revision ID: 0032
Revises: 0031

CERIC-ERIC (open access to materials and characterisation instruments, calls
for proposals twice a year): its news feed, kept to calls, schools and access,
and its Call for proposals page, watched for changes. Checked by hand in
December 2026.
"""
from alembic import op
import sqlalchemy as sa

revision = '0032'
down_revision = '0031'
branch_labels = None
depends_on = None

_SOURCES = [
    ("CERIC-ERIC news (calls, schools, access)", "feed", "https://www.ceric-eric.eu/feed/",
     "call, school, training, access, proposals, deadline"),
    ("CERIC-ERIC: call for proposals", "page", "https://www.ceric-eric.eu/users/call-for-proposals/", None),
]

_sources = sa.table('opportunity_sources', sa.column('name', sa.String), sa.column('kind', sa.String),
                    sa.column('url', sa.String), sa.column('keywords', sa.String), sa.column('active', sa.Boolean))


def upgrade() -> None:
    op.bulk_insert(_sources, [{'name': n, 'kind': k, 'url': u, 'keywords': kw, 'active': True}
                              for n, k, u, kw in _SOURCES])


def downgrade() -> None:
    for name, _, url, _ in _SOURCES:
        op.execute(sa.text("DELETE FROM opportunity_sources WHERE name = :name AND url = :url")
                   .bindparams(name=name, url=url))
