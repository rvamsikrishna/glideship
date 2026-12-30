"""Code review: reviewers per repo, review runs, findings, assignments, misses

Revision ID: c0de9e71e301
Revises: 123b8bd68e28
Create Date: 2026-12-28 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c0de9e71e301"
down_revision: str | None = "123b8bd68e28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _base_columns() -> list[sa.Column]:
    """Fresh ``id`` and timestamp columns (a Column can belong to one table only)."""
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
        sa.Column("pull_request_id", sa.UUID(), nullable=False),
        sa.Column("bud_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"]),
        sa.ForeignKeyConstraint(["pull_request_id"], ["pull_requests.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bud_id"], ["bud_documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    ]


def _create_runs() -> None:
    op.create_table(
        "pr_review_runs",
        *_base_columns(),
        sa.Column("task_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("round", sa.Integer(), server_default="1", nullable=False),
        sa.Column("head_sha", sa.String(length=40), nullable=False),
        sa.Column("base_sha", sa.String(length=40), nullable=False),
        sa.Column("diff_hash", sa.String(length=64), nullable=False),
        sa.Column("changed_files", sa.Integer(), server_default="0", nullable=False),
        sa.Column("changed_lines", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "stats",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("candidate_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("posted_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("github_review_id", sa.BigInteger(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["task_id"], ["bud_agent_tasks.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_pr_review_runs_pr", "pr_review_runs", ["pull_request_id", "created_at"])
    op.create_index("ix_pr_review_runs_org_created", "pr_review_runs", ["org_id", "created_at"])
    op.create_index("ix_pr_review_runs_bud", "pr_review_runs", ["bud_id"])


def _create_findings() -> None:
    op.create_table(
        "pr_review_findings",
        *_base_columns(),
        sa.Column("run_id", sa.UUID(), nullable=True),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("reviewer_user_id", sa.UUID(), nullable=True),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("file", sa.String(length=1000), nullable=False),
        sa.Column("line", sa.Integer(), nullable=True),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("head_sha", sa.String(length=40), nullable=True),
        sa.Column("github_comment_id", sa.BigInteger(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["pr_review_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reviewer_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    table = "pr_review_findings"
    op.create_index("ix_pr_review_findings_pr", table, ["pull_request_id", "status"])
    op.create_index("ix_pr_review_findings_org_created", table, ["org_id", "created_at"])
    op.create_index("ix_pr_review_findings_bud", table, ["bud_id"])
    op.create_index("ix_pr_review_findings_comment", table, ["org_id", "github_comment_id"])
    op.create_index("ix_pr_review_findings_reviewer", table, ["reviewer_user_id"])


def _create_assignments() -> None:
    op.create_table(
        "pr_review_assignments",
        *_base_columns(),
        sa.Column("reviewer_id", sa.UUID(), nullable=True),
        sa.Column("slot", sa.String(length=20), nullable=False),
        sa.Column("load", sa.Integer(), server_default="0", nullable=False),
        sa.Column("over_limit", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_response_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rounds", sa.Integer(), server_default="1", nullable=False),
        sa.ForeignKeyConstraint(["reviewer_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("pull_request_id", name="uq_pr_review_assignment_pr"),
    )
    table = "pr_review_assignments"
    op.create_index("ix_pr_review_assignments_reviewer", table, ["org_id", "reviewer_id"])
    op.create_index("ix_pr_review_assignments_bud", table, ["bud_id"])


def _create_misses() -> None:
    op.create_table(
        "pr_review_misses",
        *_base_columns(),
        sa.Column("bug_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("decided_by_id", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["bug_id"], ["bugs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["decided_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("bug_id", name="uq_pr_review_miss_bug"),
    )
    table = "pr_review_misses"
    op.create_index("ix_pr_review_misses_org_status", table, ["org_id", "status", "created_at"])
    op.create_index("ix_pr_review_misses_pr", table, ["pull_request_id"])


def upgrade() -> None:
    op.execute("ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'review_requested'")
    op.execute("ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'review_update'")
    _create_runs()
    _create_findings()
    _create_assignments()
    _create_misses()

    for slot in ("primary", "secondary"):
        column = f"{slot}_reviewer_id"
        op.add_column("tracked_repositories", sa.Column(column, sa.UUID(), nullable=True))
        op.create_foreign_key(
            f"tracked_repositories_{column}_fkey",
            "tracked_repositories",
            "users",
            [column],
            ["id"],
            ondelete="SET NULL",
        )

    table = "pull_requests"
    op.add_column(table, sa.Column("head_sha", sa.String(length=40), nullable=True))
    op.add_column(
        table,
        sa.Column("approval_required", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column(table, sa.Column("approved_by_user_id", sa.UUID(), nullable=True))
    op.add_column(table, sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(table, sa.Column("approved_sha", sa.String(length=40), nullable=True))
    op.create_foreign_key(
        "pull_requests_approved_by_user_id_fkey",
        table,
        "users",
        ["approved_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    # Postgres can't drop an enum value, so the notification types stay.
    op.drop_constraint(
        "pull_requests_approved_by_user_id_fkey", "pull_requests", type_="foreignkey"
    )
    for column in (
        "approved_sha",
        "approved_at",
        "approved_by_user_id",
        "approval_required",
        "head_sha",
    ):
        op.drop_column("pull_requests", column)
    for slot in ("secondary", "primary"):
        column = f"{slot}_reviewer_id"
        op.drop_constraint(
            f"tracked_repositories_{column}_fkey", "tracked_repositories", type_="foreignkey"
        )
        op.drop_column("tracked_repositories", column)
    op.drop_table("pr_review_misses")
    op.drop_table("pr_review_assignments")
    op.drop_table("pr_review_findings")
    op.drop_table("pr_review_runs")
