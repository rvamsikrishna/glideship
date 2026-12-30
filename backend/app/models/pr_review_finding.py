# Copyright 2025-2026 Arun Rajkumar
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""One problem a review raised on a pull request, by the AI or a person."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class FindingSource(StrEnum):
    """Who raised a finding."""

    AI = "ai"
    HUMAN = "human"


class FindingSeverity(StrEnum):
    """How much a finding matters."""

    # Should be fixed before merging.
    IMPORTANT = "important"
    # Worth fixing, but doesn't hold the merge.
    NIT = "nit"
    # A real problem that was there before this pull request.
    PRE_EXISTING = "pre_existing"


class FindingStatus(StrEnum):
    """What became of a finding."""

    OPEN = "open"
    # The code changed and the problem is gone.
    FIXED = "fixed"
    # The thread was resolved with no change to the code.
    DISMISSED = "dismissed"


class PRReviewFinding(BaseModel):
    """A single review finding and what the author did about it."""

    __tablename__ = "pr_review_findings"
    __table_args__ = (
        Index("ix_pr_review_findings_pr", "pull_request_id", "status"),
        Index("ix_pr_review_findings_org_created", "org_id", "created_at"),
        Index("ix_pr_review_findings_bud", "bud_id"),
        Index("ix_pr_review_findings_comment", "org_id", "github_comment_id"),
        Index("ix_pr_review_findings_reviewer", "reviewer_user_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False
    )
    pull_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pull_requests.id", ondelete="CASCADE"), nullable=False
    )
    bud_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bud_documents.id", ondelete="CASCADE"), nullable=True
    )
    # Null for a person's comment.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pr_review_runs.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    file: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="other")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=FindingStatus.OPEN.value
    )
    head_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    github_comment_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why it was closed without a fix. An important finding holds the BUD without one.
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set when it was closed in Glideship rather than on GitHub.
    resolved_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self) -> str:
        return f"<PRReviewFinding({self.severity} {self.file}:{self.line} {self.status})>"
