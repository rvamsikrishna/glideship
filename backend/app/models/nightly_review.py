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

"""The nightly review of code already in a repository, and the problems it found."""

import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class NightlyRunStatus(StrEnum):
    """Where one night's review of one part of a repository got to."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ProblemStatus(StrEnum):
    """What people decided about a problem."""

    OPEN = "open"
    # Someone took it on; it is a bug assigned to them.
    PICKED_UP = "picked_up"
    DISMISSED = "dismissed"


class NightlyReviewRun(BaseModel):
    """One part of one repository, read on one night.

    The unique (org, night, place) row is the claim: whichever scheduler tick
    inserts it does the work, so nothing is read twice in a night.
    """

    __tablename__ = "nightly_review_runs"
    __table_args__ = (
        UniqueConstraint("org_id", "night", "place", name="uq_nightly_review_run_place"),
        Index("ix_nightly_review_runs_repo", "repo_id", "created_at"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tracked_repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    night: Mapped[date] = mapped_column(Date, nullable=False)
    # 1 for the first part read that night, 2 for the next, and so on.
    place: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=NightlyRunStatus.RUNNING.value
    )
    area: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    # The paths read, so later nights start with what was read longest ago.
    files: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    head_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    found_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When people were told about what it found.
    announced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<NightlyReviewRun({self.night} {self.area!r} {self.status})>"


class NightlyProblem(BaseModel):
    """A problem in existing code, waiting for someone to pick it up or turn it down."""

    __tablename__ = "nightly_problems"
    __table_args__ = (
        Index("ix_nightly_problems_org_status", "org_id", "status", "created_at"),
        Index("ix_nightly_problems_repo", "repo_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False
    )
    repo_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tracked_repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("nightly_review_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    file: Mapped[str] = mapped_column(String(1000), nullable=False)
    line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ProblemStatus.OPEN.value
    )
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The bug made when it was picked up.
    bug_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bugs.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self) -> str:
        return f"<NightlyProblem({self.file}:{self.line} {self.status})>"
