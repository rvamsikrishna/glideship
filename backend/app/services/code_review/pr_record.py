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

"""What a review writes on the pull request itself: its head, its risk, kept approvals."""

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_run import PRReviewRun
from app.models.pull_request import PRReviewStatus, PullRequest
from app.services.code_review.approval import carry_approvals
from app.services.code_review.risk import note_risk
from app.services.code_review.risk_rules import RiskReason
from app.services.code_review.types import ReviewTarget, ReviewWorkspace

logger = structlog.get_logger(__name__)


async def follow_head(db: AsyncSession, target: ReviewTarget, head_sha: str) -> None:
    """Record the commit actually fetched; it can be newer than the last webhook."""
    pr = await db.get(PullRequest, target.pull_request_id, populate_existing=True)
    if pr is not None and pr.head_sha != head_sha:
        pr.head_sha = head_sha
        await db.commit()


async def save_risk(
    db: AsyncSession, target: ReviewTarget, workspace: ReviewWorkspace, reasons: list[RiskReason]
) -> None:
    """Add to the pull request's risk what was learned about the commit under review."""
    pr = await db.get(
        PullRequest, target.pull_request_id, populate_existing=True, with_for_update=True
    )
    # Commits that arrived meanwhile are judged by their own review.
    if pr is not None and pr.head_sha == workspace.head_sha:
        note_risk(pr, reasons, workspace.head_sha)
    await db.commit()


async def carry_over(
    db: AsyncSession, target: ReviewTarget, last: PRReviewRun, head_sha: str
) -> None:
    """The change is line for line what was reviewed: the review and approval still hold."""
    pr = await db.get(PullRequest, target.pull_request_id, populate_existing=True)
    if pr is not None and carry_approvals(pr, last.head_sha, head_sha):
        pr.review_status = PRReviewStatus.APPROVED
    last.head_sha = head_sha
    await db.commit()
    logger.info("code_review_unchanged", pr_number=target.number)
