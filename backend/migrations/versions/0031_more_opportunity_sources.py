"""Opportunities: more sources, none needing an account or a newsletter

Revision ID: 0031
Revises: 0030

The EU Funding & Tenders portal (its search service with the portal's public
key; kind "eu", the keywords are what it searches for): open and forthcoming
calls for Euratom and research infrastructures, and for semiconductors and
materials. Feeds of EuroNanoLab (nanofabrication schools), E-MRS and
Europractice. Pages watched for changes: NFFA-Europe's Apply page, ESRF's
news for users, ILL's proposal round and its HERCULES school. All checked by
hand in December 2026.
"""
from alembic import op
import sqlalchemy as sa

revision = '0031'
down_revision = '0030'
branch_labels = None
depends_on = None

_EU = "https://api.tech.ec.europa.eu/search-api/prod/rest/search?apiKey=SEDIA"
_SOURCES = [
    ("EU Funding & Tenders: Euratom, research infrastructures", "eu", _EU, 'Euratom, "research infrastructures"'),
    ("EU Funding & Tenders: semiconductors and materials", "eu", _EU,
     '"semiconductor", "2D materials", chips, "advanced materials", microelectronics, nanotechnology'),
    ("EuroNanoLab (nanofabrication schools and training)", "feed", "https://www.euronanolab.eu/feed/", None),
    ("E-MRS (European Materials Research Society)", "feed", "https://www.european-mrs.com/rss.xml", None),
    ("Europractice (chip design and fabrication)", "feed", "https://www.europractice-ic.com/feed/", None),
    ("NFFA-Europe: how to apply (access calls)", "page", "https://nffa.eu/apply/", None),
    ("ESRF: latest news for users", "page", "https://www.esrf.fr/home/UsersAndScience/latest-news-for-users.html", None),
    ("ILL: applying for beamtime", "page",
     "https://www.ill.eu/en/for-ill-users/applying-for-beamtime/your-standard-proposal-from-a-to-z/", None),
    ("ILL: HERCULES school (neutrons and synchrotron)", "page", "https://www.ill.eu/en/education/hercules-school/", None),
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
