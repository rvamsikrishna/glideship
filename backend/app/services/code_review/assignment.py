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

"""Picks the person who reviews a pull request: the primary, or else the secondary.

The primary reviewer is asked unless they wrote the PR, are away, or already
have as much on as the org's limit; then the secondary is. When both are busy
the one with less on is asked, and the assignment says so.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.pr_review_assignment import PRReviewAssignment, ReviewerSlot
from app.models.pull_request import PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.repositories.followup_away import AwayRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.services.appraisals.org_clock import org_today
from app.services.bud_timeline import record_event
from app.services.code_review.approval import NO_REVIEWER_KEY
from app.services.code_review.notices import no_reviewer, review_requested
from app.services.github_app_auth import get_installation_token
from app.services.github_review_requests import GitHubReviewRequests
from app.services.notifications.notice import Notice
from app.services.org_settings import get_code_review_settings

logger = structlog.get_logger(__name__)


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


async def assign_reviewer(
    db: AsyncSession, org: Organization, pull_request_id: uuid.UUID, *, ai_failed: bool = False
) -> PRReviewAssignment | None:
    """Ask a person to review the PR, or ask them again after new commits. Commits."""
    # Locked: a push and the end of a review can both land here at once.
    pr = (
        await db.execute(
            select(PullRequest)
            .where(PullRequest.id == pull_request_id, PullRequest.org_id == org.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if pr is None or pr.state != PRState.OPEN or pr.repo_id is None or _approved_now(pr):
        await db.commit()
        return None
    repo = await db.get(TrackedRepository, pr.repo_id)
    if repo is None or not (repo.primary_reviewer_id or repo.secondary_reviewer_id):
        await db.commit()
        return None
    candidates = await load_candidates(db, pr, repo)
    current = await PRReviewAssignmentRepository(db, org_id=org.id).for_pr(pr.id)
    if current is not None and _still_fits(current, candidates):
        return await _ask_again(db, org, pr, current, candidates, ai_failed=ai_failed)

    choice = choose(candidates, get_code_review_settings(org.config).busy_limit)
    if choice is None:
        await _report_nobody(db, pr, candidates)
        return None
    assignment = _record(db, pr, current, choice)
    if pr.metadata_ and NO_REVIEWER_KEY in pr.metadata_:
        pr.metadata_ = {k: v for k, v in pr.metadata_.items() if k != NO_REVIEWER_KEY}
    if pr.bud_id is not None:
        await record_event(
            db,
            org.id,
            pr.bud_id,
            "reviewer_assigned",
            detail={
                "pr_number": pr.github_pr_number,
                "html_url": pr.html_url,
                "reviewer_name": choice.candidate.name,
                "slot": choice.candidate.slot.value,
                "reason": choice.reason,
                "over_limit": choice.over_limit,
            },
        )
    notice = review_requested(db, pr, choice.candidate.user_id, again=False, ai_failed=ai_failed)
    await db.commit()
    await _tell(org, pr, choice.candidate.github_login, notice)
    return assignment


def _approved_now(pr: PullRequest) -> bool:
    return pr.approved_sha is not None and pr.approved_sha == pr.head_sha


def _still_fits(current: PRReviewAssignment, candidates: list[Candidate]) -> bool:
    """Whether the person already reviewing can carry on. Being busy doesn't end a review."""
    return any(c.user_id == current.reviewer_id and c.blocked is None for c in candidates)


def _record(
    db: AsyncSession, pr: PullRequest, current: PRReviewAssignment | None, choice: Choice
) -> PRReviewAssignment:
    row = current or PRReviewAssignment(
        id=uuid.uuid4(), org_id=pr.org_id, pull_request_id=pr.id, rounds=0
    )
    row.bud_id = pr.bud_id
    row.reviewer_id = choice.candidate.user_id
    row.slot = choice.candidate.slot.value
    row.load = choice.candidate.load
    row.over_limit = choice.over_limit
    row.reason = choice.reason[:300]
    row.requested_at = datetime.now(UTC)
    row.first_response_at = None
    row.completed_at = None
    row.rounds += 1
    db.add(row)
    return row


async def _ask_again(
    db: AsyncSession,
    org: Organization,
    pr: PullRequest,
    current: PRReviewAssignment,
    candidates: list[Candidate],
    *,
    ai_failed: bool,
) -> PRReviewAssignment:
    """New commits after a reviewer answered need their eyes again.

    Someone who hasn't answered yet already has the request, so they aren't
    messaged for every push.
    """
    if current.completed_at is None or current.reviewer_id is None:
        await db.commit()
        return current
    current.completed_at = None
    current.rounds += 1
    notice = review_requested(db, pr, current.reviewer_id, again=True, ai_failed=ai_failed)
    login = next(c.github_login for c in candidates if c.user_id == current.reviewer_id)
    await db.commit()
    await _tell(org, pr, login, notice)
    return current


async def _tell(org: Organization, pr: PullRequest, login: str | None, notice: Notice) -> None:
    """Request the review on GitHub and send the messages, after the commit."""
    notice.send()
    token = await get_installation_token(org)
    if token and login:
        await GitHubReviewRequests(token).request_reviewer(
            pr.github_repo_full_name, pr.github_pr_number, login
        )


async def _report_nobody(db: AsyncSession, pr: PullRequest, candidates: list[Candidate]) -> None:
    """Say once per reason that neither reviewer could be asked."""
    reason = "; ".join(f"{c.name} {c.blocked}" for c in candidates) + "."
    if (pr.metadata_ or {}).get(NO_REVIEWER_KEY) == reason:
        await db.commit()
        return
    pr.metadata_ = {**(pr.metadata_ or {}), NO_REVIEWER_KEY: reason}
    logger.info("code_review_no_reviewer", pr_number=pr.github_pr_number)
    owner = await _bud_owner(db, pr)
    if pr.bud_id is not None:
        await record_event(
            db,
            pr.org_id,
            pr.bud_id,
            "reviewer_not_found",
            detail={
                "pr_number": pr.github_pr_number,
                "html_url": pr.html_url,
                "reason": reason,
            },
        )
    notice = no_reviewer(db, pr, owner, reason) if owner else None
    await db.commit()
    if notice is not None:
        notice.send()


async def _bud_owner(db: AsyncSession, pr: PullRequest) -> uuid.UUID | None:
    from app.repositories.bud import BUDRepository

    if pr.bud_id is None:
        return pr.author_user_id
    bud = await BUDRepository(db, org_id=pr.org_id).get_by_id(pr.bud_id)
    return bud.assignee_id if bud and bud.assignee_id else pr.author_user_id
