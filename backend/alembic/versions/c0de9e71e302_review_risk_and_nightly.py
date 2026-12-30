"""Code review: risk levels, second approval, closing findings with a reason, nightly review

Revision ID: c0de9e71e302
Revises: c0de9e71e301
Create Date: 2026-12-29 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c0de9e71e302"
down_revision: str | None = "c0de9e71e301"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _base_columns() -> list[sa.Column]:
    """Fresh id, timestamps, org and repository columns."""
    return [
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("repo_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"]),
        sa.ForeignKeyConstraint(["repo_id"], ["tracked_repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    ]


def _json(name: str, default: str | None = None) -> sa.Column:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=default,
        nullable=default is None,
    )


def _create_nightly() -> None:
    op.create_table(
        "nightly_review_runs",
        *_base_columns(),
        sa.Column("night", sa.Date(), nullable=False),
        sa.Column("place", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("area", sa.String(length=500), server_default="", nullable=False),
        _json("files", "[]"),
        sa.Column("head_sha", sa.String(length=40), nullable=True),
        sa.Column("found_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("announced_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "night", "place", name="uq_nightly_review_run_place"),
    )
    op.create_index(
        "ix_nightly_review_runs_repo", "nightly_review_runs", ["repo_id", "created_at"]
    )
    op.create_table(
        "nightly_problems",
        *_base_columns(),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column("file", sa.String(length=1000), nullable=False),
        sa.Column("line", sa.Integer(), nullable=True),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("decided_by_id", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("bug_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["nightly_review_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["decided_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["bug_id"], ["bugs.id"], ondelete="SET NULL"),
    )
    op.create_index(
        "ix_nightly_problems_org_status", "nightly_problems", ["org_id", "status", "created_at"]
    )
    op.create_index("ix_nightly_problems_repo", "nightly_problems", ["repo_id"])


def _user_fk(table: str, column: str) -> None:
    op.create_foreign_key(
        f"{table}_{column}_fkey", table, "users", [column], ["id"], ondelete="SET NULL"
    )


def upgrade() -> None:
    op.execute("ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'nightly_problems'")

    table = "pull_requests"
    op.add_column(table, sa.Column("risk_level", sa.String(length=10), nullable=True))
    op.add_column(table, _json("risk"))
    op.add_column(table, sa.Column("second_approved_by_user_id", sa.UUID(), nullable=True))
    op.add_column(
        table, sa.Column("second_approved_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(table, sa.Column("second_approved_sha", sa.String(length=40), nullable=True))
    _user_fk(table, "second_approved_by_user_id")

    table = "tracked_repositories"
    op.add_column(
        table, sa.Column("second_approval", sa.Boolean(), server_default="false", nullable=False)
    )
    op.add_column(table, _json("risk_paths", "[]"))

    table = "pr_review_assignments"
    op.add_column(table, sa.Column("place", sa.Integer(), server_default="1", nullable=False))
    op.drop_constraint("uq_pr_review_assignment_pr", table, type_="unique")
    op.create_unique_constraint(
        "uq_pr_review_assignment_place", table, ["pull_request_id", "place"]
    )

    table = "pr_review_findings"
    op.add_column(table, sa.Column("resolution_note", sa.Text(), nullable=True))
    op.add_column(table, sa.Column("resolved_by_id", sa.UUID(), nullable=True))
    _user_fk(table, "resolved_by_id")

    _create_nightly()


def downgrade() -> None:
    # Postgres can't drop an enum value, so the notification type stays.
    op.drop_table("nightly_problems")
    op.drop_table("nightly_review_runs")

    table = "pr_review_findings"
    op.drop_constraint(f"{table}_resolved_by_id_fkey", table, type_="foreignkey")
    op.drop_column(table, "resolved_by_id")
    op.drop_column(table, "resolution_note")

    table = "pr_review_assignments"
    op.execute("DELETE FROM pr_review_assignments WHERE place > 1")
    op.drop_constraint("uq_pr_review_assignment_place", table, type_="unique")
    op.create_unique_constraint("uq_pr_review_assignment_pr", table, ["pull_request_id"])
    op.drop_column(table, "place")

    op.drop_column("tracked_repositories", "risk_paths")
    op.drop_column("tracked_repositories", "second_approval")

    table = "pull_requests"
    op.drop_constraint(f"{table}_second_approved_by_user_id_fkey", table, type_="foreignkey")
    for column in (
        "second_approved_sha",
        "second_approved_at",
        "second_approved_by_user_id",
        "risk",
        "risk_level",
    ):
        op.drop_column(table, column)
