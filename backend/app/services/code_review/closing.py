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

"""Closing an important finding with a reason instead of a fix."""

import uuid
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.pr_review_finding import FindingStatus, PRReviewFinding
from app.models.pull_request import PRState, PullRequest
from app.models.user import User
from app.repositories.bud import BUDRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pull_request import PullRequestRepository
from app.schemas.code_review import OpenProblemRead
from app.services.bud_timeline import record_event
from app.services.code_review.comments import MARKER, safe_text
from app.services.github_app_auth import get_installation_token
from app.services.github_review_requests import GitHubReviewRequests

logger = structlog.get_logger(__name__)


async def open_problems(
    db: AsyncSession, org_id: uuid.UUID, bud_id: uuid.UUID
) -> list[OpenProblemRead]:
    """What the AI found on the BUD's pull requests that still holds it."""
    prs = {
        pr.id: pr
        for pr in await PullRequestRepository(db, org_id=org_id).list_for_bud(bud_id)
        if pr.state is not PRState.CLOSED
    }
    holding = await PRReviewFindingRepository(db, org_id=org_id).holding(list(prs))
    return [
        OpenProblemRead(
            id=finding.id,
            pr_number=prs[pr_id].github_pr_number,
            pr_url=prs[pr_id].html_url,
            repo_name=prs[pr_id].github_repo_full_name.split("/")[-1],
            file=finding.file,
            line=finding.line,
            title=finding.title,
            body=finding.body,
            closed_without_reason=finding.status == FindingStatus.DISMISSED.value,
        )
        for pr_id, findings in holding.items()
        for finding in findings
    ]


async def close_problem(
    db: AsyncSession, finding: PRReviewFinding, pr: PullRequest, person: User, reason: str
) -> None:
    """Record why it won't be fixed, answer on GitHub, and let the BUD move on. Commits."""
    from app.services.pr_auto_transition import check_all_prs_merged

    finding.status = FindingStatus.DISMISSED.value
    finding.resolution_note = reason
    finding.resolved_by_id = person.id
    finding.resolved_at = datetime.now(UTC)
    if pr.bud_id is not None:
        await _mark_resolved(db, pr, finding)
        await record_event(
            db,
            pr.org_id,
            pr.bud_id,
            "problem_closed",
            actor_id=person.id,
            actor_name=person.name,
            detail={
                "pr_number": pr.github_pr_number,
                "html_url": pr.html_url,
                "title": finding.title,
                "reason": reason,
            },
        )
    await db.commit()
    await _answer_on_github(db, finding, pr, person.name, reason)
    if pr.bud_id is not None:
        await check_all_prs_merged(db, pr.org_id, pr.bud_id)


async def _mark_resolved(db: AsyncSession, pr: PullRequest, finding: PRReviewFinding) -> None:
    """Take it off the open count of the BUD's Code Review tab."""
    if pr.bud_id is None:
        return
    bud = await BUDRepository(db, org_id=pr.org_id).get_by_id_for_update(pr.bud_id)
    if bud is None:
        return
    await db.refresh(bud, ["code_review_comments"])
    body = f"{finding.title}\n\n{finding.body}"
    bud.code_review_comments = [
        {**entry, "resolved": True}
        if entry.get("source") == "agent"
        and entry.get("file") == finding.file
        and entry.get("body") == body
        else entry
        for entry in bud.code_review_comments or []
    ]


async def _answer_on_github(
    db: AsyncSession, finding: PRReviewFinding, pr: PullRequest, name: str, reason: str
) -> None:
    """Reply with the reason and resolve the conversation, if it has one."""
    if finding.github_comment_id is None:
        return
    org = await db.get(Organization, pr.org_id)
    token = await get_installation_token(org) if org else None
    if not token:
        return
    github = GitHubReviewRequests(token)
    text = f"Closed in Glideship by {safe_text(name)}: {safe_text(reason)}\n\n{MARKER}"
    comment = finding.github_comment_id
    await github.reply(pr.github_repo_full_name, pr.github_pr_number, comment, text)
    await github.resolve_threads(pr.github_repo_full_name, pr.github_pr_number, {comment})
