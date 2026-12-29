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

"""Asks people to review a pull request: the primary, or else the secondary.

The primary reviewer is asked unless they wrote the PR, are away, or already
have as much on as the org's limit; then the secondary is. When both are busy
the one with less on is asked, and the assignment says so. A high-risk change
in a repository that wants two approvals goes to both.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.pr_review_assignment import PRReviewAssignment
from app.models.pull_request import PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.services.bud_timeline import record_event
from app.services.code_review.approval import (
    NO_REVIEWER_KEY,
    approval_state,
    current_approvers,
)
from app.services.code_review.candidates import Candidate, Choice, choose, load_candidates
from app.services.code_review.notices import no_reviewer, review_requested
from app.services.github_app_auth import get_installation_token
from app.services.github_review_requests import GitHubReviewRequests
from app.services.notifications.notice import Notice
from app.services.org_settings import get_code_review_settings

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _Request:
    """One person to ask on GitHub and tell, once the transaction commits."""

    login: str | None
    notice: Notice


async def assign_reviewers(
    db: AsyncSession, org: Organization, pull_request_id: uuid.UUID, *, ai_failed: bool = False
) -> None:
    """Ask as many people as the PR needs, or ask them again after new commits. Commits."""
    # Locked: a push and the end of a review can both land here at once.
    pr = (
        await db.execute(
            select(PullRequest)
            .where(PullRequest.id == pull_request_id, PullRequest.org_id == org.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    repo = await db.get(TrackedRepository, pr.repo_id) if pr and pr.repo_id else None
    if (
        pr is None
        or repo is None
        or pr.state != PRState.OPEN
        or not (repo.primary_reviewer_id or repo.secondary_reviewer_id)
    ):
        await db.commit()
        return
    state = approval_state(pr, repo)
    wanted = max(state.needed, 1)
    asked = await PRReviewAssignmentRepository(db, org_id=org.id).for_pr(pr.id)
    _release_extra(asked, wanted)
    if state.approved:
        await db.commit()
        return
    candidates = await load_candidates(db, pr, repo)
    kept = [a for a in asked if a.place <= wanted and _still_fits(a, candidates)]
    requests = [
        again
        for assignment in kept
        if (again := _ask_again(db, pr, assignment, candidates, ai_failed=ai_failed))
    ]
    limit = get_code_review_settings(org.config).busy_limit
    free = [c for c in candidates if c.user_id not in {a.reviewer_id for a in kept}]
    missing = 0
    for place in range(1, wanted + 1):
        if any(a.place == place for a in kept):
            continue
        choice = choose(free, limit)
        if choice is None:
            missing += 1
            continue
        free = [c for c in free if c.user_id != choice.candidate.user_id]
        current = next((a for a in asked if a.place == place), None)
        requests.append(
            await _ask(db, pr, current, choice, place=place, wanted=wanted, ai_failed=ai_failed)
        )
    if missing:
        requests += await _report_missing(db, pr, candidates, missing=missing, wanted=wanted)
    elif pr.metadata_ and NO_REVIEWER_KEY in pr.metadata_:
        pr.metadata_ = {k: v for k, v in pr.metadata_.items() if k != NO_REVIEWER_KEY}
    await db.commit()
    await _send(org, pr, requests)


def _still_fits(current: PRReviewAssignment, candidates: list[Candidate]) -> bool:
    """Whether the person already reviewing can carry on. Being busy doesn't end a review."""
    return any(c.user_id == current.reviewer_id and c.blocked is None for c in candidates)


def _release_extra(asked: list[PRReviewAssignment], wanted: int) -> None:
    """Stop waiting for a second reviewer once only one approval is needed."""
    for assignment in asked:
        if assignment.place > wanted and assignment.completed_at is None:
            assignment.completed_at = datetime.now(UTC)


async def _ask(
    db: AsyncSession,
    pr: PullRequest,
    current: PRReviewAssignment | None,
    choice: Choice,
    *,
    place: int,
    wanted: int,
    ai_failed: bool,
) -> _Request:
    """Record who was picked and what to tell them."""
    who = choice.candidate
    reason = choice.reason
    if place > 1:
        reason = f"High-risk change, so a second approval is needed; {reason}"
    row = current or PRReviewAssignment(
        id=uuid.uuid4(), org_id=pr.org_id, pull_request_id=pr.id, place=place, rounds=0
    )
    row.bud_id = pr.bud_id
    row.reviewer_id = who.user_id
    row.slot = who.slot.value
    row.load = who.load
    row.over_limit = choice.over_limit
    row.reason = reason[:300]
    row.requested_at = datetime.now(UTC)
    row.first_response_at = None
    row.completed_at = None
    row.rounds += 1
    db.add(row)
    if pr.bud_id is not None:
        await record_event(
            db,
            pr.org_id,
            pr.bud_id,
            "reviewer_assigned",
            detail={
                "pr_number": pr.github_pr_number,
                "html_url": pr.html_url,
                "reviewer_name": who.name,
                "slot": who.slot.value,
                "reason": row.reason,
                "over_limit": choice.over_limit,
            },
        )
    notice = review_requested(
        db, pr, who.user_id, again=False, ai_failed=ai_failed, approvals=wanted
    )
    return _Request(who.github_login, notice)


def _ask_again(
    db: AsyncSession,
    pr: PullRequest,
    current: PRReviewAssignment,
    candidates: list[Candidate],
    *,
    ai_failed: bool,
) -> _Request | None:
    """New commits after a reviewer answered need their eyes again.

    Someone who hasn't answered yet already has the request, so they aren't
    messaged for every push. Nor is someone whose approval still counts.
    """
    reviewer = current.reviewer_id
    if current.completed_at is None or reviewer is None or reviewer in current_approvers(pr):
        return None
    current.completed_at = None
    current.rounds += 1
    login = next(c.github_login for c in candidates if c.user_id == reviewer)
    return _Request(login, review_requested(db, pr, reviewer, again=True, ai_failed=ai_failed))


async def _send(org: Organization, pr: PullRequest, requests: list[_Request]) -> None:
    """Send the messages and request the reviews on GitHub, after the commit."""
    for request in requests:
        request.notice.send()
    logins = [request.login for request in requests if request.login]
    token = await get_installation_token(org) if logins else None
    if token:
        for login in logins:
            await GitHubReviewRequests(token).request_reviewer(
                pr.github_repo_full_name, pr.github_pr_number, login
            )


async def _report_missing(
    db: AsyncSession, pr: PullRequest, candidates: list[Candidate], *, missing: int, wanted: int
) -> list[_Request]:
    """Say once per reason that too few of the repository's reviewers could be asked."""
    blocked = [f"{c.name} {c.blocked}" for c in candidates if c.blocked]
    if wanted > 1:
        # Anyone can stand in, so say so rather than leave the BUD waiting.
        who = "Two other people have" if missing > 1 else "One other person has"
        blocked = blocked or ["The repository has only one reviewer"]
        reason = f"{'; '.join(blocked)}. {who} to approve this high-risk change."
    else:
        reason = f"{'; '.join(blocked)}."
    if (pr.metadata_ or {}).get(NO_REVIEWER_KEY) == reason:
        return []
    pr.metadata_ = {**(pr.metadata_ or {}), NO_REVIEWER_KEY: reason}
    logger.info("code_review_no_reviewer", pr_number=pr.github_pr_number, missing=missing)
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
    return [_Request(None, no_reviewer(db, pr, owner, reason))] if owner else []


async def _bud_owner(db: AsyncSession, pr: PullRequest) -> uuid.UUID | None:
    from app.repositories.bud import BUDRepository

    if pr.bud_id is None:
        return pr.author_user_id
    bud = await BUDRepository(db, org_id=pr.org_id).get_by_id(pr.bud_id)
    return bud.assignee_id if bud and bud.assignee_id else pr.author_user_id
