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

"""A person changes how risky a pull request is, and what follows from it."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.pull_request import PRState, PullRequest
from app.models.user import User
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.services.bud_timeline import record_event
from app.services.code_review.approval import NO_REVIEWER_KEY
from app.services.code_review.assignment import assign_reviewers
from app.services.code_review.risk import set_risk
from app.services.code_review.risk_rules import RiskLevel


class RiskChangeError(Exception):
    """The person may not change this level; the message is shown to them."""


async def change_risk(
    db: AsyncSession,
    org: Organization,
    pr: PullRequest,
    person: User,
    level: RiskLevel,
    reason: str,
) -> None:
    """Record the new level, then ask for a second reviewer or let the BUD move on. Commits."""
    from app.services.pr_auto_transition import check_all_prs_merged

    login = (person.github_username or "").lower()
    if person.id == pr.author_user_id or (login and login == pr.author_github_login.lower()):
        raise RiskChangeError("Someone other than the author has to change the risk")
    # A review that is just ending writes here too.
    await db.refresh(pr, with_for_update=True)
    before = pr.risk_level
    set_risk(pr, level, person, reason)
    if pr.bud_id is not None:
        await record_event(
            db,
            pr.org_id,
            pr.bud_id,
            "risk_changed",
            actor_id=person.id,
            actor_name=person.name,
            detail={
                "pr_number": pr.github_pr_number,
                "html_url": pr.html_url,
                "from": before,
                "to": level.value,
                "reason": reason,
            },
        )
    await db.commit()
    asked = await PRReviewAssignmentRepository(db, org_id=pr.org_id).for_pr(pr.id)
    if pr.state == PRState.OPEN and (asked or NO_REVIEWER_KEY in (pr.metadata_ or {})):
        # Before that, the AI review is still to finish, and it asks people when it does.
        await assign_reviewers(db, org, pr.id)
    if pr.bud_id is not None:
        await check_all_prs_merged(db, pr.org_id, pr.bud_id)
