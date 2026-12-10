"""Opportunities: schools, fellowships, calls and access programmes

Revision ID: 0029
Revises: 0028

New tables opportunity_sources (where the logbook looks for them on its own:
an RSS/Atom feed, an iCal calendar, an Indico category, or a web page watched
for changes; optional keywords; when last checked and the error if any) and
opportunities (title, kind, organiser, link, deadline, dates, place, funding,
description, tags; pending / published / dismissed; the source and its own
id for it, so nothing is added twice; a newsletter's text). users gets
opportunity_digest, the weekly e-mail of new ones (off).

The sources start with the ones checked by hand in December 2026 (IAEA and
ICTP Indico, CERN schools, ENEN, EURO-LABS, RIANA, COST, LEAPS, ReMade@ARI,
EURAXESS, FCT); admins change them under Opportunities → Sources.
"""
from alembic import op
import sqlalchemy as sa

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None

_NOW = sa.text('(CURRENT_TIMESTAMP)')

_SOURCES = [
    ("IAEA conferences and meetings", "indico", "https://conferences.iaea.org/export/categ/1.json?from=today",
     "school, training, course, workshop, fellowship"),
    ("ICTP and joint ICTP–IAEA schools", "indico", "https://indico.ictp.it/export/categ/2l131.json?from=today",
     "school, training, course"),
    ("CERN schools", "indico", "https://indico.cern.ch/export/categ/1279.json?from=today", None),
    ("ENEN (European Nuclear Education Network)", "feed", "https://enen.eu/index.php/feed/",
     "grant, school, mobility, travel, course, phd, fellowship"),
    ("EURO-LABS", "feed", "https://web.infn.it/EURO-LABS/feed/", "access, call, school, workshop"),
    ("RIANA", "feed", "https://www.riana-project.eu/feed/", "call, access, school, training, exchange"),
    ("COST events", "feed", "https://www.cost.eu/cost-events/feed/", "training school, grant, call"),
    ("LEAPS (light sources)", "feed", "https://www.leaps-initiative.eu/feed/", "school, call, access"),
    ("ReMade@ARI calls", "page", "https://remade-project.eu/index.php/user-access-guidelines/calls-schedule/", None),
    ("EURAXESS funding", "page", "https://euraxess.ec.europa.eu/funding/search", None),
    ("FCT open calls", "page", "https://www.fct.pt/concursos?tab=open&paged=1", None),
]


def upgrade() -> None:
    sources = op.create_table(
        'opportunity_sources',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('url', sa.String(500), nullable=False),
        sa.Column('keywords', sa.String(500), nullable=True),
        sa.Column('active', sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column('last_checked_at', sa.DateTime(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('page_hash', sa.String(64), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=_NOW, nullable=False),
    )
    op.create_table(
        'opportunities',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('title', sa.String(300), nullable=False),
        sa.Column('kind', sa.String(20), server_default='other', nullable=False),
        sa.Column('organiser', sa.String(200), nullable=True),
        sa.Column('url', sa.String(1000), nullable=True),
        sa.Column('deadline', sa.Date(), nullable=True),
        sa.Column('starts_on', sa.Date(), nullable=True),
        sa.Column('ends_on', sa.Date(), nullable=True),
        sa.Column('location', sa.String(200), nullable=True),
        sa.Column('funding', sa.String(300), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('tags', sa.String(300), nullable=True),
        sa.Column('status', sa.String(20), server_default='pending', nullable=False),
        sa.Column('source_id', sa.Integer(), sa.ForeignKey('opportunity_sources.id', ondelete='SET NULL'), nullable=True),
        sa.Column('external_id', sa.String(500), nullable=True),
        sa.Column('from_newsletter', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('raw_text', sa.Text(), nullable=True),
        sa.Column('added_by_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('reviewed_by_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('published_at', sa.DateTime(), nullable=True),
        sa.Column('in_digest_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=_NOW, nullable=False),
        sa.UniqueConstraint('source_id', 'external_id'),
    )
    op.create_index('ix_opportunities_status', 'opportunities', ['status'])
    op.create_index('ix_opportunities_deadline', 'opportunities', ['deadline'])
    with op.batch_alter_table('users') as batch:
        batch.add_column(sa.Column('opportunity_digest', sa.Boolean(), server_default=sa.false(), nullable=False))

    op.bulk_insert(sources, [{'name': n, 'kind': k, 'url': u, 'keywords': kw, 'active': True}
                             for n, k, u, kw in _SOURCES])


def downgrade() -> None:
    with op.batch_alter_table('users') as batch:
        batch.drop_column('opportunity_digest')
    op.drop_table('opportunities')
    op.drop_table('opportunity_sources')
