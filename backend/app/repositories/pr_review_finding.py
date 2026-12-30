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

"""Data access for review findings."""

import uuid
from collections import defaultdict
from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_finding import (
    FindingSeverity,
    FindingSource,
    FindingStatus,
    PRReviewFinding,
)
from app.models.pull_request import PullRequest
from app.repositories.base import BaseRepository, rowcount


class PRReviewFindingRepository(BaseRepository[PRReviewFinding]):
    """Review findings in one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        super().__init__(PRReviewFinding, db, org_id=org_id)
        self._org = org_id

    async def list_for_pr(
        self, pull_request_id: uuid.UUID, *, source: FindingSource | None = None
    ) -> list[PRReviewFinding]:
        """The PR's findings, oldest first."""
        stmt = self._scoped(
            select(PRReviewFinding)
            .where(PRReviewFinding.pull_request_id == pull_request_id)
            .order_by(PRReviewFinding.created_at)
        )
        if source is not None:
            stmt = stmt.where(PRReviewFinding.source == source.value)
        return list((await self._db.scalars(stmt)).all())

    async def list_for_bud(self, bud_id: uuid.UUID) -> list[PRReviewFinding]:
        """Findings on every PR of the BUD, oldest first."""
        stmt = self._scoped(
            select(PRReviewFinding)
            .where(PRReviewFinding.bud_id == bud_id)
            .order_by(PRReviewFinding.created_at)
        )
        return list((await self._db.scalars(stmt)).all())

    async def comment_known(self, github_comment_id: int) -> bool:
        """Whether a GitHub comment is already recorded as a finding."""
        stmt = self._scoped(
            select(PRReviewFinding.id)
            .where(PRReviewFinding.github_comment_id == github_comment_id)
            .limit(1)
        )
        return (await self._db.execute(stmt)).first() is not None

    async def in_thread(
        self,
        pull_request_id: uuid.UUID,
        comment_ids: Collection[int],
        places: Collection[tuple[str, int]],
    ) -> list[PRReviewFinding]:
        """The findings a GitHub thread is about.

        By comment id; a finding whose id was never learned matches on its place.
        """
        by_place = PRReviewFinding.github_comment_id.is_(None) & tuple_(
            PRReviewFinding.file, PRReviewFinding.line
        ).in_(list(places) or [("", -1)])
        stmt = self._scoped(
            select(PRReviewFinding).where(
                PRReviewFinding.pull_request_id == pull_request_id,
                or_(PRReviewFinding.github_comment_id.in_(list(comment_ids)), by_place),
            )
        )
        return list((await self._db.scalars(stmt)).all())

    async def holding(
        self, pull_request_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[PRReviewFinding]]:
        """Important AI findings, by PR, neither fixed nor closed with a reason."""
        if not pull_request_ids:
            return {}
        unexplained = and_(
            PRReviewFinding.status == FindingStatus.DISMISSED.value,
            PRReviewFinding.resolution_note.is_(None),
        )
        stmt = self._scoped(
            select(PRReviewFinding)
            .where(
                PRReviewFinding.pull_request_id.in_(list(pull_request_ids)),
                PRReviewFinding.source == FindingSource.AI.value,
                PRReviewFinding.severity == FindingSeverity.IMPORTANT.value,
                or_(PRReviewFinding.status == FindingStatus.OPEN.value, unexplained),
            )
            .order_by(PRReviewFinding.created_at)
        )
        found: dict[uuid.UUID, list[PRReviewFinding]] = defaultdict(list)
        for finding in (await self._db.scalars(stmt)).all():
            found[finding.pull_request_id].append(finding)
        return dict(found)

    async def settle(self, ids: Collection[uuid.UUID], status: FindingStatus) -> None:
        """Set the status of findings that are still open."""
        if not ids:
            return
        await self._db.execute(
            sql_update(PRReviewFinding)
            .where(
                PRReviewFinding.org_id == self._org,
                PRReviewFinding.id.in_(list(ids)),
                PRReviewFinding.status == FindingStatus.OPEN.value,
            )
            .values(status=status.value, resolved_at=datetime.now(UTC))
        )

    async def dismissed_titles(
        self, repo_id: uuid.UUID, since: datetime, limit: int
    ) -> list[tuple[str, str]]:
        """``(category, title)`` of AI findings the repo's authors turned down."""
        stmt = (
            select(PRReviewFinding.category, PRReviewFinding.title)
            .join(PullRequest, PullRequest.id == PRReviewFinding.pull_request_id)
            .where(
                PRReviewFinding.org_id == self._org,
                PullRequest.repo_id == repo_id,
                PRReviewFinding.source == FindingSource.AI.value,
                PRReviewFinding.status == FindingStatus.DISMISSED.value,
                PRReviewFinding.created_at >= since,
            )
            .order_by(PRReviewFinding.created_at.desc())
            .limit(limit)
        )
        return [(row[0], row[1]) for row in (await self._db.execute(stmt)).all()]

    async def common_categories(
        self, repo_id: uuid.UUID, since: datetime, *, at_least: int, limit: int
    ) -> list[tuple[str, int]]:
        """The kinds of important finding that keep coming back in a repo."""
        count = func.count(PRReviewFinding.id)
        stmt = (
            select(PRReviewFinding.category, count)
            .join(PullRequest, PullRequest.id == PRReviewFinding.pull_request_id)
            .where(
                PRReviewFinding.org_id == self._org,
                PullRequest.repo_id == repo_id,
                PRReviewFinding.severity == FindingSeverity.IMPORTANT.value,
                PRReviewFinding.status != FindingStatus.DISMISSED.value,
                PRReviewFinding.category != "other",
                PRReviewFinding.created_at >= since,
            )
            .group_by(PRReviewFinding.category)
            .having(count >= at_least)
            .order_by(count.desc(), PRReviewFinding.category)
            .limit(limit)
        )
        return [(row[0], int(row[1])) for row in (await self._db.execute(stmt)).all()]

    async def repoint_reviewer(self, source: uuid.UUID, target: uuid.UUID) -> int:
        """Move a merged-away member's review comments to the surviving one."""
        result = await self._db.execute(
            sql_update(PRReviewFinding)
            .where(PRReviewFinding.org_id == self._org, PRReviewFinding.reviewer_user_id == source)
            .values(reviewer_user_id=target)
        )
        return rowcount(result)
