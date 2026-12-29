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

"""Starts the automated review, and hands over to a person when it ends."""

import uuid

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bud import BUDDocument, BUDStatus
from app.models.bud_agent_task import BUDAgentTask
from app.models.organization import AIProvider, Organization
from app.models.pull_request import PullRequest
from app.models.tracked_repository import TrackedRepository
from app.repositories.bud import BUDRepository
from app.repositories.bud_agent_task import BUDAgentTaskRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pr_review_run import PRReviewRunRepository
from app.repositories.pull_request import PullRequestRepository
from app.services.agent_phase_support import phase_unsupported_reason
from app.services.bud_agent_trigger import create_agent_task_for_stage
from app.services.bud_repo_paths import confirmed_repo_paths, resolve_confirmed_repos
from app.services.bud_timeline import record_event
from app.services.code_review.approval import approval_state
from app.services.code_review.assignment import assign_reviewers
from app.services.code_review.notices import merged_too_soon
from app.services.code_review.risk import ensure_risk

logger = structlog.get_logger(__name__)

_STAGE = BUDStatus.CODE_REVIEW.value


async def start_code_review(
    db: AsyncSession,
    org_id: uuid.UUID,
    bud: BUDDocument,
    *,
    triggered_by: uuid.UUID | None = None,
) -> BUDAgentTask | None:
    """Queue the automated review of a BUD's pull requests. Commits.

    It always goes first. When it can't run at all (delivery AI is off, or the
    provider can't read files) the reviewers are asked straight away.
    """
    if bud.status != BUDStatus.CODE_REVIEW:
        return None
    await _confirm_repos(db, org_id, bud)
    org = await db.get(Organization, org_id)
    task = None
    if org is not None and not phase_unsupported_reason(
        org.ai_provider or AIProvider.claude, _STAGE
    ):
        task = await create_agent_task_for_stage(
            bud, _STAGE, org_id, db, triggered_by=triggered_by, force=True
        )
    if task is not None:
        return task
    active = await BUDAgentTaskRepository(db, org_id=org_id).get_active_for_bud(bud.id)
    if active is not None and active.task_type == _STAGE:
        # That run re-checks for newer commits when it ends.
        return None
    logger.info("code_review_without_ai", bud_id=str(bud.id))
    await ask_people(db, org_id, bud.id, ai_failed=True)
    return None


async def _confirm_repos(db: AsyncSession, org_id: uuid.UUID, bud: BUDDocument) -> None:
    """Fill in the repositories of a BUD moved here by hand."""
    if confirmed_repo_paths(bud):
        return
    impacted = {str(r["repo_id"]) for r in bud.impacted_repos or [] if r.get("repo_id")}
    confirmed = await resolve_confirmed_repos(db, org_id, impacted) if impacted else []
    if confirmed:
        bud.metadata_ = {**(bud.metadata_ or {}), "confirmed_repos": confirmed}


async def after_ai_review(
    db: AsyncSession, org_id: uuid.UUID, bud_id: uuid.UUID, *, failed: bool
) -> None:
    """Review again if commits arrived meanwhile; otherwise ask the reviewers."""
    from app.services.pr_auto_transition import check_all_prs_merged

    # The review may have carried an approval over to a commit merged meanwhile.
    await check_all_prs_merged(db, org_id, bud_id)
    bud = await BUDRepository(db, org_id=org_id).get_by_id(bud_id)
    if bud is None or bud.status != BUDStatus.CODE_REVIEW:
        return
    if not failed and await _head_moved(db, org_id, bud_id):
        logger.info("code_review_new_commits", bud_id=str(bud_id))
        if await start_code_review(db, org_id, bud) is not None:
            return
    await ask_people(db, org_id, bud_id, ai_failed=failed)


async def note_merged_risk(db: AsyncSession, pr: PullRequest) -> None:
    """Judge commits merged before a review read them, where the level decides anything."""
    repo = await db.get(TrackedRepository, pr.repo_id) if pr.repo_id else None
    org = await db.get(Organization, pr.org_id)
    if repo is not None and repo.second_approval and org is not None:
        await ensure_risk(db, org, pr)


async def report_early_merge(db: AsyncSession, pr: PullRequest) -> None:
    """Tell the BUD's owner when a merged pull request is what holds it in review."""
    if pr.bud_id is None:
        return
    bud = await BUDRepository(db, org_id=pr.org_id).get_by_id(pr.bud_id)
    if bud is None or bud.status != BUDStatus.CODE_REVIEW:
        return
    repo = await db.get(TrackedRepository, pr.repo_id) if pr.repo_id else None
    state = approval_state(pr, repo)
    holding = await PRReviewFindingRepository(db, org_id=pr.org_id).holding([pr.id])
    open_problems = len(holding.get(pr.id, []))
    approvals = 0 if state.satisfied else state.needed - state.given
    if not approvals and not open_problems:
        return
    await record_event(
        db,
        pr.org_id,
        bud.id,
        "merged_without_approval" if approvals else "merged_with_problems",
        detail={
            "pr_number": pr.github_pr_number,
            "html_url": pr.html_url,
            "approvals": approvals,
            "open_problems": open_problems,
        },
    )
    owner = bud.assignee_id or pr.author_user_id
    notice = (
        merged_too_soon(db, pr, owner, approvals=approvals, open_problems=open_problems)
        if owner
        else None
    )
    await db.commit()
    if notice is not None:
        notice.send()


async def _head_moved(db: AsyncSession, org_id: uuid.UUID, bud_id: uuid.UUID) -> bool:
    """Whether an open PR got commits after the review that just finished read it.

    A PR with no finished review (its clone is missing, or its review failed)
    is left alone, or the two would start each other forever.
    """
    runs = PRReviewRunRepository(db, org_id=org_id)
    for pr in await PullRequestRepository(db, org_id=org_id).get_open_for_bud(bud_id):
        last = await runs.last_completed(pr.id)
        latest = (await runs.latest_by_pr([pr.id])).get(pr.id)
        if last is None or latest is None or latest.id != last.id:
            continue
        if pr.head_sha is not None and last.head_sha != pr.head_sha:
            return True
    return False


async def ask_people(
    db: AsyncSession, org_id: uuid.UUID, bud_id: uuid.UUID, *, ai_failed: bool
) -> None:
    """Ask reviewers for each open pull request on the BUD."""
    org = await db.get(Organization, org_id)
    if org is None:
        return
    prs = await PullRequestRepository(db, org_id=org_id).get_open_for_bud(bud_id)
    ids = [pr.id for pr in prs]
    latest = await PRReviewRunRepository(db, org_id=org_id).latest_by_pr(ids)
    for pr_id in ids:
        run = latest.get(pr_id)
        unread = ai_failed or run is None or run.status == "failed"
        try:
            pr = await db.get(PullRequest, pr_id)
            if pr is not None:
                await ensure_risk(db, org, pr)
            await assign_reviewers(db, org, pr_id, ai_failed=unread)
        except Exception:
            await db.rollback()
            await db.refresh(org)
            logger.exception("code_review_assign_failed", pull_request_id=str(pr_id))
