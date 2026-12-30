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

"""Data access for who reviews which pull request, and how busy they are."""

import uuid
from collections import Counter, defaultdict
from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bud import BUDDocument, BUDStatus
from app.models.pr_review_assignment import PRReviewAssignment
from app.models.pull_request import PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.models.user import OrgToUser, User
from app.repositories.base import BaseRepository, rowcount


class PRReviewAssignmentRepository(BaseRepository[PRReviewAssignment]):
    """Reviewer assignments in one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        super().__init__(PRReviewAssignment, db, org_id=org_id)
        self._org = org_id

    async def for_pr(self, pull_request_id: uuid.UUID) -> list[PRReviewAssignment]:
        """Who was asked to review the PR, the first reviewer first."""
        return (await self.by_pr([pull_request_id])).get(pull_request_id, [])

    async def by_pr(
        self, pull_request_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[PRReviewAssignment]]:
        """Assignments keyed by PR. One that nobody was asked about has no key."""
        if not pull_request_ids:
            return {}
        stmt = self._scoped(
            select(PRReviewAssignment)
            .where(PRReviewAssignment.pull_request_id.in_(list(pull_request_ids)))
            .order_by(PRReviewAssignment.place)
        )
        found: dict[uuid.UUID, list[PRReviewAssignment]] = defaultdict(list)
        for assignment in (await self._db.scalars(stmt)).all():
            found[assignment.pull_request_id].append(assignment)
        return dict(found)

    async def active_members(self, user_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, User]:
        """Which of ``user_ids`` are active members of this org."""
        if not user_ids:
            return {}
        stmt = (
            select(User)
            .join(OrgToUser, OrgToUser.user_id == User.id)
            .where(
                OrgToUser.org_id == self._org,
                User.is_active.is_(True),
                User.id.in_(list(user_ids)),
            )
        )
        return {user.id: user for user in (await self._db.scalars(stmt)).unique().all()}

    async def list_members(self) -> list[User]:
        """Every active member of this org, by name."""
        stmt = (
            select(User)
            .join(OrgToUser, OrgToUser.user_id == User.id)
            .where(OrgToUser.org_id == self._org, User.is_active.is_(True))
            .order_by(User.name)
        )
        return list((await self._db.scalars(stmt)).unique().all())

    async def names(self, user_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        """Names of members of this org, former ones included."""
        if not user_ids:
            return {}
        stmt = (
            select(User.id, User.name)
            .join(OrgToUser, OrgToUser.user_id == User.id)
            .where(OrgToUser.org_id == self._org, User.id.in_(list(user_ids)))
        )
        return {row[0]: row[1] for row in (await self._db.execute(stmt)).all()}

    async def loads(
        self, user_ids: Collection[uuid.UUID], *, except_pr: uuid.UUID
    ) -> dict[uuid.UUID, int]:
        """How much each person has on: open PRs in their name plus BUDs in development.

        A PR is in someone's name when they wrote it or were asked to review it
        and haven't finished. ``except_pr`` is the PR being assigned.
        """
        ids = list(user_ids)
        if not ids:
            return {}
        load: Counter[uuid.UUID] = Counter()
        authored = (
            select(PullRequest.author_user_id, func.count())
            .where(
                PullRequest.org_id == self._org,
                PullRequest.state == PRState.OPEN,
                PullRequest.author_user_id.in_(ids),
                PullRequest.id != except_pr,
            )
            .group_by(PullRequest.author_user_id)
        )
        reviewing = (
            select(PRReviewAssignment.reviewer_id, func.count())
            .join(PullRequest, PullRequest.id == PRReviewAssignment.pull_request_id)
            .where(
                PRReviewAssignment.org_id == self._org,
                PRReviewAssignment.reviewer_id.in_(ids),
                PRReviewAssignment.completed_at.is_(None),
                PullRequest.state == PRState.OPEN,
                PullRequest.id != except_pr,
            )
            .group_by(PRReviewAssignment.reviewer_id)
        )
        developing = (
            select(BUDDocument.assignee_id, func.count())
            .where(
                BUDDocument.org_id == self._org,
                BUDDocument.status == BUDStatus.DEVELOPMENT,
                BUDDocument.assignee_id.in_(ids),
            )
            .group_by(BUDDocument.assignee_id)
        )
        for stmt in (authored, reviewing, developing):
            for user_id, count in (await self._db.execute(stmt)).all():
                load[user_id] += int(count)
        return {user_id: load[user_id] for user_id in ids}

    async def repoint_reviewer(self, source: uuid.UUID, target: uuid.UUID) -> int:
        """Move a merged-away member's reviews, approvals and repo roles to the surviving one."""
        moved = 0
        for model, column in (
            (PRReviewAssignment, PRReviewAssignment.reviewer_id),
            (PullRequest, PullRequest.approved_by_user_id),
            (PullRequest, PullRequest.second_approved_by_user_id),
            (TrackedRepository, TrackedRepository.primary_reviewer_id),
            (TrackedRepository, TrackedRepository.secondary_reviewer_id),
        ):
            result = await self._db.execute(
                sql_update(model)
                .where(model.org_id == self._org, column == source)
                .values({column: target})
            )
            moved += rowcount(result)
        # The two stubs may have been one repo's primary and secondary.
        await self._db.execute(
            sql_update(TrackedRepository)
            .where(
                TrackedRepository.org_id == self._org,
                TrackedRepository.primary_reviewer_id == TrackedRepository.secondary_reviewer_id,
            )
            .values(secondary_reviewer_id=None)
        )
        # Nor can one person approve twice.
        await self._db.execute(
            sql_update(PullRequest)
            .where(
                PullRequest.org_id == self._org,
                PullRequest.approved_by_user_id == PullRequest.second_approved_by_user_id,
            )
            .values(
                second_approved_by_user_id=None, second_approved_at=None, second_approved_sha=None
            )
        )
        return moved
