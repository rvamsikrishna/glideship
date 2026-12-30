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

"""Tells the people on the org's list what the nightly review found."""

import uuid

import structlog

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.nightly_review import NightlyProblem
from app.models.notification import NotificationType
from app.models.tracked_repository import TrackedRepository
from app.repositories.nightly_review import NightlyProblemRepository, NightlyRunRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.schemas.code_review import NightlyReviewSettings
from app.services.code_review.comments import safe_text
from app.services.notifications.categories import NotificationCategory
from app.services.notifications.notice import stage_notice
from app.services.slack_mrkdwn import escape_mrkdwn

logger = structlog.get_logger(__name__)

LINK = "/learnings"
_LISTED = 10


async def announce(org_id: uuid.UUID, nightly: NightlyReviewSettings) -> None:
    """Send one message about everything found since the last one. Once per finding."""
    async with AsyncSessionLocal() as db:
        people = await PRReviewAssignmentRepository(db, org_id=org_id).active_members(
            nightly.recipient_ids
        )
        if not people:
            logger.warning("nightly_review_no_recipients", org_id=str(org_id))
            return
        runs = await NightlyRunRepository(db, org_id=org_id).take_unannounced()
        found = await NightlyProblemRepository(db, org_id=org_id).undecided(run_ids=runs)
        if not found:
            await db.commit()
            return
        problems = [(problem, repo) for problem, repo, _sha in found]
        count = len(problems)
        title = (
            "1 older problem found overnight"
            if count == 1
            else (f"{count} older problems found overnight")
        )
        repos = sorted({repo.name for _, repo in problems})
        notice = stage_notice(
            db,
            org_id=org_id,
            user_ids=set(people),
            kind=NotificationType.NIGHTLY_PROBLEMS,
            category=NotificationCategory.NIGHTLY_REVIEW,
            title=title,
            message=f"In {', '.join(repos)}. Pick up the ones worth fixing, or dismiss them.",
            link=LINK,
            slack_text=slack_text(title, problems),
        )
        await db.commit()
    notice.send()
    logger.info("nightly_review_announced", org_id=str(org_id), found=count, people=len(people))


def slack_text(title: str, problems: list[tuple[NightlyProblem, TrackedRepository]]) -> str:
    """The Slack message: each problem on its own line, and where to decide."""
    lines = [f"*{title}* in code that is already live:"]
    for problem, repo in problems[:_LISTED]:
        place = f"{repo.name}/{problem.file}" + (f":{problem.line}" if problem.line else "")
        lines.append(f"• {escape_mrkdwn(safe_text(problem.title))} (`{escape_mrkdwn(place)}`)")
    if len(problems) > _LISTED:
        lines.append(f"and {len(problems) - _LISTED} more")
    lines.append(f"<{settings.frontend_url}{LINK}|Pick them up or dismiss them>")
    return "\n".join(lines)
