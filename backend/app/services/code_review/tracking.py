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

"""Records what people do on a pull request, from GitHub's events.

How fast a reviewer answered, the problems they raised, and whether the author
fixed or turned down each finding. The learnings pages read these.
"""

import hashlib
import uuid
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_finding import (
    FindingSeverity,
    FindingSource,
    FindingStatus,
    PRReviewFinding,
)
from app.models.pull_request import PullRequest
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.schemas.github import GitHubComment, GitHubReview, GitHubReviewThread
from app.services.code_review.approval import clear_approval, may_approve, record_approval
from app.services.code_review.comments import MARKER

logger = structlog.get_logger(__name__)

_APPROVED = "APPROVED"
_CHANGES_REQUESTED = "CHANGES_REQUESTED"
_DECISIONS = (_APPROVED, _CHANGES_REQUESTED)
_MINOR_PREFIXES = ("nit", "minor", "optional", "question")


def is_own_post(login: str, body: str | None) -> bool:
    """Whether a comment is one of our own coming back from GitHub.

    Needs the marker and an app account: anyone could copy the marker.
    """
    return login.endswith("[bot]") and MARKER in (body or "")


async def note_review(
    db: AsyncSession, pr: PullRequest, review: GitHubReview, reviewer_id: uuid.UUID | None
) -> None:
    """Record a submitted review: the reviewer's speed, and any approval."""
    if reviewer_id is None or reviewer_id == pr.author_user_id:
        return
    state = review.state.upper()
    now = datetime.now(UTC)
    assignment = await PRReviewAssignmentRepository(db, org_id=pr.org_id).for_pr(pr.id)
    counts = await may_approve(db, pr, reviewer_id)
    if assignment is not None:
        if assignment.reviewer_id == reviewer_id and assignment.first_response_at is None:
            assignment.first_response_at = now
        # Someone else's approval ends the wait too.
        answered = state in _DECISIONS and assignment.reviewer_id == reviewer_id
        if answered or (state == _APPROVED and counts):
            assignment.completed_at = now
    if state == _APPROVED and counts:
        record_approval(pr, reviewer_id, review.commit_id)
    elif state == _CHANGES_REQUESTED and counts:
        clear_approval(pr)
    await db.flush()


def note_dismissed(pr: PullRequest, reviewer_id: uuid.UUID | None) -> bool:
    """Withdraw the approval if the review dismissed on GitHub was the one that gave it."""
    if pr.approved_by_user_id is None or pr.approved_by_user_id != reviewer_id:
        return False
    clear_approval(pr)
    return True


async def note_comment(
    db: AsyncSession, pr: PullRequest, comment: GitHubComment, reviewer_id: uuid.UUID | None
) -> None:
    """Record a person's comment on a line of code as a problem they caught."""
    if (
        not comment.path
        or comment.in_reply_to_id is not None
        or comment.user.login.endswith("[bot]")
        or comment.user.login.lower() == pr.author_github_login.lower()
        or (reviewer_id is not None and reviewer_id == pr.author_user_id)
    ):
        return
    findings = PRReviewFindingRepository(db, org_id=pr.org_id)
    if await findings.comment_known(comment.id):
        return
    text = " ".join(comment.body.split())
    minor = text.lower().startswith(_MINOR_PREFIXES)
    db.add(
        PRReviewFinding(
            org_id=pr.org_id,
            pull_request_id=pr.id,
            bud_id=pr.bud_id,
            source=FindingSource.HUMAN.value,
            reviewer_user_id=reviewer_id,
            fingerprint=hashlib.sha256(f"github:{comment.id}".encode()).hexdigest(),
            file=comment.path[:1000],
            line=comment.line,
            severity=(FindingSeverity.NIT if minor else FindingSeverity.IMPORTANT).value,
            title=text[:300],
            body=comment.body[:5000],
            status=FindingStatus.OPEN.value,
            head_sha=comment.commit_id or pr.head_sha,
            github_comment_id=comment.id,
        )
    )
    await db.flush()


async def note_thread(
    db: AsyncSession, pr: PullRequest, thread: GitHubReviewThread, *, resolved: bool
) -> None:
    """Record that a conversation was resolved, or opened again.

    Resolved after new commits means fixed; resolved on the commit it was raised
    on means the author turned it down.
    """
    findings = await PRReviewFindingRepository(db, org_id=pr.org_id).in_thread(
        pr.id,
        [c.id for c in thread.comments],
        [(c.path, c.line) for c in thread.comments if c.path and c.line is not None],
    )
    for finding in findings:
        if not resolved:
            finding.status = FindingStatus.OPEN.value
            finding.resolved_at = None
        elif finding.status == FindingStatus.OPEN.value:
            moved = finding.head_sha != pr.head_sha
            finding.status = (FindingStatus.FIXED if moved else FindingStatus.DISMISSED).value
            finding.resolved_at = datetime.now(UTC)
    await db.flush()
