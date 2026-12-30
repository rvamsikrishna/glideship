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

"""Rows behind the review numbers on the learnings pages."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Exists, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_assignment import PRReviewAssignment
from app.models.pr_review_finding import (
    FindingSeverity,
    FindingSource,
    FindingStatus,
    PRReviewFinding,
)
from app.models.pr_review_miss import MissStatus, PRReviewMiss
from app.models.pr_review_run import PRReviewRun, ReviewRunStatus
from app.models.pull_request import PullRequest

_DONE = (ReviewRunStatus.COMPLETED.value, ReviewRunStatus.SUPERSEDED.value)


@dataclass(frozen=True)
class AuthoredPR:
    """One reviewed pull request, from its author's side."""

    created_at: datetime
    important: int
    approved: bool
    rounds: int


@dataclass(frozen=True)
class AnsweredReview:
    """One review request someone answered."""

    requested_at: datetime
    first_response_at: datetime


class PRReviewInsightsRepository:
    """Read-only review statistics for one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        self._db = db
        self._org = org_id

    async def authored(self, user_id: uuid.UUID, since: datetime) -> list[AuthoredPR]:
        """The person's pull requests that the automated review has read."""
        important = (
            select(func.count(PRReviewFinding.id))
            .where(
                PRReviewFinding.pull_request_id == PullRequest.id,
                PRReviewFinding.severity == FindingSeverity.IMPORTANT.value,
                PRReviewFinding.status != FindingStatus.DISMISSED.value,
            )
            .correlate(PullRequest)
            .scalar_subquery()
        )
        stmt = (
            select(
                PullRequest.created_at,
                important,
                PullRequest.approved_at.is_not(None),
                func.coalesce(PRReviewAssignment.rounds, 1),
            )
            .outerjoin(
                PRReviewAssignment,
                and_(
                    PRReviewAssignment.pull_request_id == PullRequest.id,
                    PRReviewAssignment.place == 1,
                ),
            )
            .where(
                PullRequest.org_id == self._org,
                PullRequest.author_user_id == user_id,
                PullRequest.created_at >= since,
                self._was_read(),
            )
        )
        return [AuthoredPR(*row) for row in (await self._db.execute(stmt)).all()]

    async def answered(
        self, since: datetime, *, reviewer_id: uuid.UUID | None = None
    ) -> list[AnsweredReview]:
        """Review requests answered since then, by one person or by anyone."""
        stmt = select(PRReviewAssignment.requested_at, PRReviewAssignment.first_response_at).where(
            PRReviewAssignment.org_id == self._org,
            PRReviewAssignment.first_response_at >= since,
        )
        if reviewer_id is not None:
            stmt = stmt.where(PRReviewAssignment.reviewer_id == reviewer_id)
        return [AnsweredReview(*row) for row in (await self._db.execute(stmt)).all()]

    async def caught_by(self, user_id: uuid.UUID, since: datetime) -> list[datetime]:
        """When the person raised each problem that wasn't turned down."""
        stmt = select(PRReviewFinding.created_at).where(
            PRReviewFinding.org_id == self._org,
            PRReviewFinding.reviewer_user_id == user_id,
            PRReviewFinding.source == FindingSource.HUMAN.value,
            PRReviewFinding.status != FindingStatus.DISMISSED.value,
            PRReviewFinding.created_at >= since,
        )
        return list((await self._db.scalars(stmt)).all())

    async def missed(
        self, since: datetime, *, approver_id: uuid.UUID | None = None
    ) -> list[datetime]:
        """When each confirmed miss was found, on PRs one person approved or on any."""
        stmt = (
            select(PRReviewMiss.created_at)
            .join(PullRequest, PullRequest.id == PRReviewMiss.pull_request_id)
            .where(
                PRReviewMiss.org_id == self._org,
                PRReviewMiss.status == MissStatus.CONFIRMED.value,
                PRReviewMiss.created_at >= since,
            )
        )
        if approver_id is not None:
            stmt = stmt.where(
                or_(
                    PullRequest.approved_by_user_id == approver_id,
                    PullRequest.second_approved_by_user_id == approver_id,
                )
            )
        return list((await self._db.scalars(stmt)).all())

    async def categories(
        self, since: datetime, limit: int, *, author_id: uuid.UUID | None = None
    ) -> list[tuple[str, int]]:
        """The most common kinds of problem found, in one author's work or everyone's."""
        count = func.count(PRReviewFinding.id)
        stmt = (
            select(PRReviewFinding.category, count)
            .join(PullRequest, PullRequest.id == PRReviewFinding.pull_request_id)
            .where(
                PRReviewFinding.org_id == self._org,
                PRReviewFinding.status != FindingStatus.DISMISSED.value,
                PRReviewFinding.severity != FindingSeverity.PRE_EXISTING.value,
                PRReviewFinding.category != "other",
                PRReviewFinding.created_at >= since,
            )
            .group_by(PRReviewFinding.category)
            .order_by(count.desc(), PRReviewFinding.category)
            .limit(limit)
        )
        if author_id is not None:
            stmt = stmt.where(PullRequest.author_user_id == author_id)
        return [(row[0], int(row[1])) for row in (await self._db.execute(stmt)).all()]

    async def finding_counts(self, since: datetime) -> dict[tuple[str, str], int]:
        """Findings per ``(source, status)``."""
        stmt = (
            select(PRReviewFinding.source, PRReviewFinding.status, func.count())
            .where(PRReviewFinding.org_id == self._org, PRReviewFinding.created_at >= since)
            .group_by(PRReviewFinding.source, PRReviewFinding.status)
        )
        return {(row[0], row[1]): int(row[2]) for row in (await self._db.execute(stmt)).all()}

    async def pull_requests_read(self, since: datetime) -> int:
        """How many pull requests opened since then the automated review has read."""
        stmt = select(func.count(PullRequest.id)).where(
            PullRequest.org_id == self._org, PullRequest.created_at >= since, self._was_read()
        )
        return int((await self._db.execute(stmt)).scalar_one())

    async def approval_waits(self, since: datetime) -> Sequence[tuple[datetime, datetime]]:
        """``(opened, approved)`` of pull requests approved since then."""
        # The last approval ends the wait. Postgres skips nulls here.
        approved = func.greatest(PullRequest.approved_at, PullRequest.second_approved_at)
        stmt = select(PullRequest.created_at, approved).where(
            PullRequest.org_id == self._org, approved >= since
        )
        return [(row[0], row[1]) for row in (await self._db.execute(stmt)).all()]

    @staticmethod
    def _was_read() -> Exists:
        return exists().where(
            PRReviewRun.pull_request_id == PullRequest.id, PRReviewRun.status.in_(_DONE)
        )
