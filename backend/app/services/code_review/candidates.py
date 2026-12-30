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

"""Which of a repository's reviewers can take a pull request, and who is picked."""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_assignment import ReviewerSlot
from app.models.pull_request import PullRequest
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.repositories.followup_away import AwayRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.services.appraisals.org_clock import org_today


@dataclass(frozen=True)
class Candidate:
    """One of the repository's reviewers, and why they can't take this PR if so."""

    user_id: uuid.UUID
    slot: ReviewerSlot
    name: str
    github_login: str | None
    load: int
    blocked: str | None = None


@dataclass(frozen=True)
class Choice:
    """Who was picked and why."""

    candidate: Candidate
    over_limit: bool
    reason: str


def choose(candidates: list[Candidate], busy_limit: int) -> Choice | None:
    """The reviewer to ask, from candidates in primary-then-secondary order."""
    free = [c for c in candidates if c.blocked is None]
    if not free:
        return None
    passed_over = [f"{c.name} {c.blocked}" for c in candidates if c.blocked]
    for candidate in free:
        if candidate.load < busy_limit:
            why = "; ".join(passed_over)
            return Choice(candidate, over_limit=False, reason=why or f"{candidate.slot} reviewer")
        passed_over.append(f"{candidate.name} is busy ({candidate.load} open)")
    # ``min`` keeps the first on a tie, which is the primary.
    least = min(free, key=lambda c: c.load)
    return Choice(least, over_limit=True, reason=f"{'; '.join(passed_over)}; asked anyway")


async def load_candidates(
    db: AsyncSession, pr: PullRequest, repo: TrackedRepository
) -> list[Candidate]:
    """The repository's reviewers with their load and availability."""
    slots = [
        (user_id, slot)
        for user_id, slot in (
            (repo.primary_reviewer_id, ReviewerSlot.PRIMARY),
            (repo.secondary_reviewer_id, ReviewerSlot.SECONDARY),
        )
        if user_id is not None
    ]
    ids = [user_id for user_id, _ in slots]
    assignments = PRReviewAssignmentRepository(db, org_id=pr.org_id)
    members = await assignments.active_members(ids)
    loads = await assignments.loads(ids, except_pr=pr.id)
    away = await AwayRepository(db, org_id=pr.org_id).away_on(ids, await org_today(db, pr.org_id))
    return [
        Candidate(
            user_id=user_id,
            slot=slot,
            name=members[user_id].name if user_id in members else "A former member",
            github_login=members[user_id].github_username if user_id in members else None,
            load=loads.get(user_id, 0),
            blocked=_blocked(pr, members.get(user_id), away),
        )
        for user_id, slot in slots
    ]


def _blocked(pr: PullRequest, user: User | None, away: set[uuid.UUID]) -> str | None:
    if user is None:
        return "is no longer active"
    if user.id == pr.author_user_id or (
        user.github_username and user.github_username.lower() == pr.author_github_login.lower()
    ):
        return "wrote it"
    if user.id in away:
        return "is on leave"
    if not user.github_username:
        return "has no GitHub username"
    return None
