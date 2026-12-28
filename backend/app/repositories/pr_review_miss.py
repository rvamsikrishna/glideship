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

"""Data access for bugs that a review let through."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bug import Bug
from app.models.pr_review_miss import MissStatus, PRReviewMiss
from app.models.pull_request import PullRequest
from app.repositories.base import BaseRepository


class PRReviewMissRepository(BaseRepository[PRReviewMiss]):
    """Missed bugs in one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        super().__init__(PRReviewMiss, db, org_id=org_id)
        self._org = org_id

    async def for_bug(self, bug_id: uuid.UUID) -> PRReviewMiss | None:
        """The miss recorded for a bug, if any."""
        stmt = self._scoped(select(PRReviewMiss).where(PRReviewMiss.bug_id == bug_id))
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_with_context(
        self, status: MissStatus, limit: int = 50
    ) -> list[tuple[PRReviewMiss, Bug, PullRequest]]:
        """Misses in ``status`` with their bug and pull request, newest first."""
        stmt = (
            select(PRReviewMiss, Bug, PullRequest)
            .join(Bug, Bug.id == PRReviewMiss.bug_id)
            .join(PullRequest, PullRequest.id == PRReviewMiss.pull_request_id)
            .where(PRReviewMiss.org_id == self._org, PRReviewMiss.status == status.value)
            .order_by(PRReviewMiss.created_at.desc())
            .limit(limit)
        )
        return [(row[0], row[1], row[2]) for row in (await self._db.execute(stmt)).all()]

    async def confirmed_for_repo(
        self, repo_id: uuid.UUID, since: datetime, limit: int
    ) -> list[tuple[str, str]]:
        """``(category, explanation)`` of confirmed misses in a repo, newest first."""
        stmt = (
            select(PRReviewMiss.category, PRReviewMiss.explanation)
            .join(PullRequest, PullRequest.id == PRReviewMiss.pull_request_id)
            .where(
                PRReviewMiss.org_id == self._org,
                PRReviewMiss.status == MissStatus.CONFIRMED.value,
                PullRequest.repo_id == repo_id,
                PRReviewMiss.created_at >= since,
            )
            .order_by(PRReviewMiss.created_at.desc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in (await self._db.execute(stmt)).all()]
