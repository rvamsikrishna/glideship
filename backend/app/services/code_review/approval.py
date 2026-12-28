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

# ``pull_requests.metadata`` key holding why nobody could be asked to review.
NO_REVIEWER_KEY = "no_reviewer_reason"


@dataclass(frozen=True)
class ApprovalState:
    """Whether a pull request needs an approval, and has it."""

    required: bool
    approved: bool

    @property
    def satisfied(self) -> bool:
        """Whether approval holds nothing up."""
        return self.approved or not self.required


def approval_state(pr: PullRequest, repo: TrackedRepository | None) -> ApprovalState:
    """Where ``pr`` stands. An approval of an earlier commit doesn't count."""
    has_reviewers = repo is not None and bool(
        repo.primary_reviewer_id or repo.secondary_reviewer_id
    )
    return ApprovalState(
        required=pr.approval_required and has_reviewers,
        approved=pr.approved_at is not None and pr.approved_sha == pr.head_sha,
    )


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

    The repository's two reviewers and whoever was asked can approve. When none
    of them could (one reviewer, who wrote the PR), any other member can.
    """
    if user_id is None or user_id == pr.author_user_id or pr.repo_id is None:
        return False
    assignments = PRReviewAssignmentRepository(db, org_id=pr.org_id)
    if user_id not in await assignments.active_members([user_id]):
        return False
    repo = await db.get(TrackedRepository, pr.repo_id)
    assignment = await assignments.for_pr(pr.id)
    named = {
        reviewer
        for reviewer in (
            repo.primary_reviewer_id if repo else None,
            repo.secondary_reviewer_id if repo else None,
            assignment.reviewer_id if assignment else None,
        )
        if reviewer is not None and reviewer != pr.author_user_id
    }
    able = set(await assignments.active_members(named))
    return user_id in able or not able


def record_approval(pr: PullRequest, user_id: uuid.UUID, sha: str | None) -> None:
    """Note who approved which commit."""
    pr.approved_by_user_id = user_id
    pr.approved_at = datetime.now(UTC)
    pr.approved_sha = sha or pr.head_sha


def clear_approval(pr: PullRequest) -> None:
    """Withdraw an approval, after changes are requested or it is dismissed."""
    pr.approved_by_user_id = None
    pr.approved_at = None
    pr.approved_sha = None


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
