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

"""When a merged pull request counts as reviewed.

A pull request opened since reviews became required counts once it is merged
and one of its repository's reviewers approved the commit that was merged. A
repository with no reviewers set has nobody to ask, so merging is enough there.

A repository can also ask for a second person's approval on high-risk changes.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pull_request import PRReviewStatus, PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.tracked_repository import TrackedRepoRepository
from app.services.code_review.risk_rules import RiskLevel

# ``pull_requests.metadata`` key holding why nobody could be asked to review.
NO_REVIEWER_KEY = "no_reviewer_reason"


@dataclass(frozen=True)
class ApprovalState:
    """How many approvals a pull request needs, and has."""

    needed: int
    given: int

    @property
    def required(self) -> bool:
        """Whether it needs any."""
        return self.needed > 0

    @property
    def approved(self) -> bool:
        """Whether it has all it needs, and at least one."""
        return self.given >= max(self.needed, 1)

    @property
    def satisfied(self) -> bool:
        """Whether approval holds nothing up."""
        return self.approved or not self.required


def approval_state(pr: PullRequest, repo: TrackedRepository | None) -> ApprovalState:
    """Where ``pr`` stands. An approval of an earlier commit doesn't count."""
    has_reviewers = repo is not None and bool(
        repo.primary_reviewer_id or repo.secondary_reviewer_id
    )
    needed = 1 if pr.approval_required and has_reviewers else 0
    if needed and repo is not None and repo.second_approval and _may_be_high_risk(pr):
        needed = 2
    return ApprovalState(needed=needed, given=len(current_approvers(pr)))


def _may_be_high_risk(pr: PullRequest) -> bool:
    """High, or not known: a change nobody could judge isn't waved through."""
    return pr.risk_level not in (RiskLevel.LOW.value, RiskLevel.MEDIUM.value)


def current_approvers(pr: PullRequest) -> list[uuid.UUID | None]:
    """Who approved the commit the pull request points at. ``None`` is someone since deleted."""
    return [
        user_id
        for user_id, at, sha in (
            (pr.approved_by_user_id, pr.approved_at, pr.approved_sha),
            (pr.second_approved_by_user_id, pr.second_approved_at, pr.second_approved_sha),
        )
        if at is not None and sha == pr.head_sha
    ]


def approved_when(pr: PullRequest) -> datetime | None:
    """When the latest approval of the current commit was given."""
    times = [
        at
        for at, sha in (
            (pr.approved_at, pr.approved_sha),
            (pr.second_approved_at, pr.second_approved_sha),
        )
        if at is not None and sha == pr.head_sha
    ]
    return max(times, default=None)


async def approval_states(
    db: AsyncSession, org_id: uuid.UUID, prs: Collection[PullRequest]
) -> dict[uuid.UUID, ApprovalState]:
    """:func:`approval_state` for several pull requests, keyed by id."""
    repos = {
        repo.id: repo
        for repo in await TrackedRepoRepository(db, org_id=org_id).list_in_org_by_ids(
            list({pr.repo_id for pr in prs if pr.repo_id is not None})
        )
    }
    return {pr.id: approval_state(pr, repos.get(pr.repo_id) if pr.repo_id else None) for pr in prs}


async def may_approve(db: AsyncSession, pr: PullRequest, user_id: uuid.UUID | None) -> bool:
    """Whether this person's approval counts.

    The repository's two reviewers and whoever was asked can approve. Where
    they are too few for the approvals needed (one of the two wrote the PR),
    other members make up the difference.
    """
    if user_id is None or user_id == pr.author_user_id or pr.repo_id is None:
        return False
    assignments = PRReviewAssignmentRepository(db, org_id=pr.org_id)
    if user_id not in await assignments.active_members([user_id]):
        return False
    repo = await db.get(TrackedRepository, pr.repo_id)
    asked = await assignments.for_pr(pr.id)
    named = {
        reviewer
        for reviewer in (
            repo.primary_reviewer_id if repo else None,
            repo.secondary_reviewer_id if repo else None,
            *(assignment.reviewer_id for assignment in asked),
        )
        if reviewer is not None and reviewer != pr.author_user_id
    }
    able = set(await assignments.active_members(named))
    if user_id in able:
        return True
    spare = max(approval_state(pr, repo).needed, 1) - len(able)
    others = [who for who in current_approvers(pr) if who not in able and who != user_id]
    return len(others) < spare


def record_approval(pr: PullRequest, user_id: uuid.UUID, sha: str | None) -> None:
    """Note who approved which commit, beside another person's approval if there is one."""
    commit = sha or pr.head_sha
    current = current_approvers(pr)
    second = pr.approved_by_user_id != user_id and (
        pr.second_approved_by_user_id == user_id
        or (pr.approved_at is not None and pr.second_approved_at is None)
        # Both are taken: replace the one that no longer counts.
        or pr.approved_by_user_id in current
    )
    if second:
        pr.second_approved_by_user_id = user_id
        pr.second_approved_at = datetime.now(UTC)
        pr.second_approved_sha = commit
    else:
        pr.approved_by_user_id = user_id
        pr.approved_at = datetime.now(UTC)
        pr.approved_sha = commit


def clear_approval(pr: PullRequest) -> None:
    """Withdraw every approval, after changes are requested."""
    pr.approved_by_user_id = pr.second_approved_by_user_id = None
    pr.approved_at = pr.second_approved_at = None
    pr.approved_sha = pr.second_approved_sha = None


def withdraw_approval(pr: PullRequest, user_id: uuid.UUID) -> bool:
    """Withdraw one person's approval. Returns whether they had given one."""
    if pr.second_approved_by_user_id != user_id:
        if pr.approved_by_user_id != user_id:
            return False
        pr.approved_by_user_id = pr.second_approved_by_user_id
        pr.approved_at = pr.second_approved_at
        pr.approved_sha = pr.second_approved_sha
    pr.second_approved_by_user_id = None
    pr.second_approved_at = None
    pr.second_approved_sha = None
    return True


def carry_approvals(pr: PullRequest, reviewed_sha: str, head_sha: str) -> bool:
    """Move approvals of ``reviewed_sha`` to a commit with the very same change."""
    first = pr.approved_at is not None and pr.approved_sha == reviewed_sha
    second = pr.second_approved_at is not None and pr.second_approved_sha == reviewed_sha
    if first:
        pr.approved_sha = head_sha
    if second:
        pr.second_approved_sha = head_sha
    return first or second


def note_new_commits(pr: PullRequest, head_sha: str) -> bool:
    """Record a push. Returns whether the head really moved.

    The approval's details stay, tied to the old commit, so it no longer counts
    but can be carried over if the change turns out to be the same.
    """
    if pr.head_sha == head_sha:
        return False
    pr.head_sha = head_sha
    if pr.state == PRState.OPEN:
        pr.review_status = PRReviewStatus.PENDING
    return True
