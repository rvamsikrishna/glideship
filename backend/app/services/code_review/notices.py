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

"""What people are told about reviews."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.notification import NotificationType
from app.models.pull_request import PullRequest
from app.services.notifications.categories import NotificationCategory
from app.services.notifications.notice import Notice, stage_notice
from app.services.slack_mrkdwn import escape_mrkdwn


def _stage(
    db: AsyncSession,
    pr: PullRequest,
    user_id: uuid.UUID,
    kind: NotificationType,
    title: str,
    message: str,
) -> Notice:
    link = f"/buds/{pr.bud_id}" if pr.bud_id else "/buds"
    return stage_notice(
        db,
        org_id=pr.org_id,
        user_ids={user_id},
        kind=kind,
        category=NotificationCategory.CODE_REVIEWS,
        title=title,
        message=message,
        link=link,
        slack_text=f"{escape_mrkdwn(message)} <{pr.html_url}|Open the pull request>"
        f" · <{settings.frontend_url}{link}|Open the BUD>",
    )


def pr_label(pr: PullRequest) -> str:
    """The pull request as people refer to it."""
    return f"{pr.github_repo_full_name.split('/')[-1]} #{pr.github_pr_number}"


def review_requested(
    db: AsyncSession,
    pr: PullRequest,
    reviewer_id: uuid.UUID,
    *,
    again: bool,
    ai_failed: bool,
    approvals: int = 1,
) -> Notice:
    """Tell a reviewer that a pull request is waiting for them."""
    label = pr_label(pr)
    if again:
        message = f"{label} has new commits and needs another look: {pr.title}"
    else:
        message = f"You're the reviewer for {label}: {pr.title}"
    message += (
        ". The automated review could not run, so check it carefully."
        if ai_failed
        else ". The automated review is done."
    )
    if approvals > 1:
        message += " It's a high-risk change, so two people have to approve it."
    return _stage(
        db, pr, reviewer_id, NotificationType.REVIEW_REQUESTED, f"Review {label}", message
    )


def no_reviewer(db: AsyncSession, pr: PullRequest, owner_id: uuid.UUID, reason: str) -> Notice:
    """Tell the BUD's owner that nobody could be asked to review."""
    label = pr_label(pr)
    message = f"{label} needs a reviewer you'll have to find. {reason}"
    return _stage(
        db, pr, owner_id, NotificationType.REVIEW_UPDATE, f"{label} needs a reviewer", message
    )


def merged_too_soon(
    db: AsyncSession, pr: PullRequest, owner_id: uuid.UUID, *, approvals: int, open_problems: int
) -> Notice:
    """Tell the BUD's owner why it stays in code review after the merge."""
    label = pr_label(pr)
    steps: list[str] = []
    if approvals:
        count = "an approval" if approvals == 1 else f"{approvals} approvals"
        steps.append(f"It still needs {count} on GitHub.")
    if open_problems:
        found = "One important problem is"
        if open_problems > 1:
            found = f"{open_problems} important problems are"
        steps.append(f"{found} still open, to fix or to close with a reason on the BUD.")
    message = f"{label} was merged, but its BUD stays in code review. {' '.join(steps)}"
    return _stage(
        db, pr, owner_id, NotificationType.REVIEW_UPDATE, f"{label} isn't ready yet", message
    )
