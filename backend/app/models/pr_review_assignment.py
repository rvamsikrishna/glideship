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

"""Who reviews a pull request, why them, and how long they took."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class ReviewerSlot(StrEnum):
    """Which of the repository's two reviewers was picked."""

    PRIMARY = "primary"
    SECONDARY = "secondary"


class PRReviewAssignment(BaseModel):
    """Someone asked to review a pull request: one person, or two when it is high risk."""

    __tablename__ = "pr_review_assignments"
    __table_args__ = (
        UniqueConstraint("pull_request_id", "place", name="uq_pr_review_assignment_place"),
        Index("ix_pr_review_assignments_reviewer", "org_id", "reviewer_id"),
        Index("ix_pr_review_assignments_bud", "bud_id"),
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
    # 1 for the reviewer every pull request gets, 2 for the second approval.
    place: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    slot: Mapped[str] = mapped_column(String(20), nullable=False)
    # What was on their plate when they were picked: open PRs plus BUDs in development.
    load: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Both reviewers were at the limit, so the less busy one was asked anyway.
    over_limit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    first_response_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # How many times they were asked again after new commits.
    rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    def __repr__(self) -> str:
        return f"<PRReviewAssignment(pr={self.pull_request_id}, reviewer={self.reviewer_id})>"
