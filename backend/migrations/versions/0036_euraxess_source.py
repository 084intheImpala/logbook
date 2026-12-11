"""Opportunities: EURAXESS funding offers as a source (all of them, not a page watch)

Revision ID: 0036
Revises: 0035

A source of the new kind "euraxess" (opportunities_fetch.parse_euraxess): the
EURAXESS search for funding offers, read page by page, each offer a pending
opportunity. The "EURAXESS funding" page watch of 0029 only said the page had
changed: it is turned off (kept, so it can be turned back on).
"""
from alembic import op
import sqlalchemy as sa

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None

NAME = "EURAXESS funding offers"
URL = "https://euraxess.ec.europa.eu/jobs/search?f%5B0%5D=offer_type%3Afunding"
OLD = "https://euraxess.ec.europa.eu/funding/search"

_sources = sa.table('opportunity_sources', sa.column('name', sa.String), sa.column('kind', sa.String),
                    sa.column('url', sa.String), sa.column('keywords', sa.String), sa.column('active', sa.Boolean))


def upgrade() -> None:
    op.bulk_insert(_sources, [{'name': NAME, 'kind': 'euraxess', 'url': URL, 'keywords': None, 'active': True}])
    op.execute(sa.text("UPDATE opportunity_sources SET active = false WHERE kind = 'page' AND url = :url")
               .bindparams(url=OLD))


def downgrade() -> None:
    op.execute(sa.text("UPDATE opportunity_sources SET active = true WHERE kind = 'page' AND url = :url")
               .bindparams(url=OLD))
    op.execute(sa.text("DELETE FROM opportunity_sources WHERE kind = 'euraxess' AND url = :url").bindparams(url=URL))
