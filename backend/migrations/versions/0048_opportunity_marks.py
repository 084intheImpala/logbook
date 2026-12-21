"""Opportunities: each person's read / starred marks, and recommendations to people or a team

Revision ID: 0048
Revises: 0047

opportunity_marks: one row per person and opportunity they marked (read_at: off their New list; starred).
opportunity_recommendations: one row per recipient (a team is expanded to its members; team_id says so),
pinned on their list until seen_at, featured in their next weekly e-mail (in_digest_at).
"""
from alembic import op
import sqlalchemy as sa

revision = '0048'
down_revision = '0047'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "opportunity_marks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("opportunity_id", sa.Integer, sa.ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("read_at", sa.DateTime, nullable=True),
        sa.Column("starred", sa.Boolean, nullable=False, server_default="false"),
        sa.UniqueConstraint("user_id", "opportunity_id"),
    )
    op.create_index("ix_opportunity_marks_user_id", "opportunity_marks", ["user_id"])
    op.create_index("ix_opportunity_marks_opportunity_id", "opportunity_marks", ["opportunity_id"])
    op.create_table(
        "opportunity_recommendations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("opportunity_id", sa.Integer, sa.ForeignKey("opportunities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("to_user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
        sa.Column("seen_at", sa.DateTime, nullable=True),
        sa.Column("in_digest_at", sa.DateTime, nullable=True),
    )
    op.create_index("ix_opportunity_recommendations_opportunity_id", "opportunity_recommendations", ["opportunity_id"])
    op.create_index("ix_opportunity_recommendations_to_user_id", "opportunity_recommendations", ["to_user_id"])


def downgrade() -> None:
    op.drop_table("opportunity_recommendations")
    op.drop_table("opportunity_marks")
