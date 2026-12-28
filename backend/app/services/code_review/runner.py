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

"""Reviews a BUD's pull requests one after another and records each run."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bud import BUDDocument
from app.models.pr_review_finding import FindingSource, FindingStatus
from app.models.pr_review_run import PRReviewRun, ReviewRunStatus
from app.models.pull_request import PRReviewStatus, PullRequest
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pr_review_run import PRReviewRunRepository
from app.services.claude_errors import ClaudeErrorCode
from app.services.claude_runner import ClaudeRunnerConfig, ProgressCallback
from app.services.code_review.agents import AgentPool
from app.services.code_review.memory import load_memory
from app.services.code_review.pipeline import ReviewBrief, run_review
from app.services.code_review.publish import publish_review
from app.services.code_review.targets import ticket_text
from app.services.code_review.types import (
    KnownFinding,
    ReviewDepth,
    ReviewError,
    ReviewOutcome,
    ReviewTarget,
    ReviewWorkspace,
)
from app.services.code_review.workspace import open_workspace, write_material

logger = structlog.get_logger(__name__)

_CODE_INDEX_TOOLS = frozenset({"code_query", "code_context", "code_impact"})


@dataclass(frozen=True)
class ReviewContext:
    """What every review of this BUD shares."""

    org_id: uuid.UUID
    task_id: uuid.UUID
    bud: BUDDocument
    config: ClaudeRunnerConfig
    guide: str
    depth: ReviewDepth
    progress: ProgressCallback | None = None


@dataclass
class ReviewTotals:
    """How the reviews of a BUD's pull requests went."""

    reviewed: int = 0
    unchanged: int = 0
    comments: int = 0
    cost_usd: float = 0.0
    errors: list[str] = field(default_factory=list)
    error_code: ClaudeErrorCode | None = None
    automation_test_plans: list[str] = field(default_factory=list)
    manual_test_plans: list[str] = field(default_factory=list)


async def review_targets(
    db: AsyncSession, context: ReviewContext, targets: list[ReviewTarget]
) -> ReviewTotals:
    """Review each target. One that fails doesn't stop the others."""
    totals = ReviewTotals()
    for target in targets:
        try:
            await _review_one(db, context, target, totals)
        except ReviewError as exc:
            totals.errors.append(f"{target.repo_name} #{target.number}: {exc}")
            await _note_failure(db, context, target, str(exc))
            logger.warning("code_review_failed", pr_number=target.number, error=str(exc)[:300])
    return totals


async def _review_one(
    db: AsyncSession, context: ReviewContext, target: ReviewTarget, totals: ReviewTotals
) -> None:
    runs = PRReviewRunRepository(db, org_id=context.org_id)
    last = await runs.last_completed(target.pull_request_id)
    # Reviews take minutes: never hold a transaction open across one.
    await db.commit()
    async with open_workspace(target, since=last.head_sha if last else None) as workspace:
        await _follow_head(db, target, workspace.head_sha)
        if last is not None and last.diff_hash == workspace.diff_hash:
            await _carry_over(db, target, last, workspace.head_sha)
            totals.unchanged += 1
            return
        run = _new_run(context, target, workspace, round_number=last.round + 1 if last else 1)
        db.add(run)
        await db.commit()
        pool = AgentPool(context.org_id, str(workspace.path), context.config, context.progress)
        try:
            job = await _brief(db, context, target, workspace, run.round)
            await db.commit()
            outcome = await run_review(pool, workspace, job)
            await publish_review(db, context.org_id, target, workspace, run, outcome)
        except Exception as exc:
            await db.rollback()
            # A rollback expires what the session loaded, and the next PR reads the BUD.
            await db.refresh(context.bud)
            await _fail(db, run.id, str(exc), pool.cost_usd)
            totals.error_code = pool.last_error_code
            if isinstance(exc, ReviewError):
                raise
            logger.exception("code_review_crashed", pr_number=target.number)
            raise ReviewError("The review stopped on an unexpected error") from exc
        finally:
            totals.cost_usd += pool.cost_usd
        _finish(run, outcome)
        await db.commit()
        totals.reviewed += 1
        totals.comments += len(outcome.findings)
        _keep_plans(totals, target, outcome)


def _new_run(
    context: ReviewContext, target: ReviewTarget, workspace: ReviewWorkspace, *, round_number: int
) -> PRReviewRun:
    return PRReviewRun(
        id=uuid.uuid4(),
        org_id=context.org_id,
        pull_request_id=target.pull_request_id,
        bud_id=target.bud_id,
        task_id=context.task_id,
        status=ReviewRunStatus.RUNNING.value,
        round=round_number,
        head_sha=workspace.head_sha,
        base_sha=workspace.base_sha,
        diff_hash=workspace.diff_hash,
        changed_files=len(workspace.files),
        changed_lines=workspace.changed_lines,
    )


async def _brief(
    db: AsyncSession,
    context: ReviewContext,
    target: ReviewTarget,
    workspace: ReviewWorkspace,
    round_number: int,
) -> ReviewBrief:
    ticket = await ticket_text(db, context.org_id, context.bud)
    path = write_material(workspace, "ticket.md", ticket)
    requirements = (
        f"Ticket BUD-{context.bud.bud_number:03d}: {context.bud.title}. Its requirements and "
        f"technical plan are in `{path}`."
    )
    tools = context.config.mcp.tool_names if context.config.mcp else []
    if _CODE_INDEX_TOOLS.intersection(tools):
        requirements += (
            "\n\nThe code_* tools search an index of the main branch, without this PR's changes. "
            f'Pass repo_id "{target.repo_id}".'
        )
    return ReviewBrief(
        target=target,
        requirements=requirements,
        guide=context.guide,
        depth=context.depth,
        round=round_number,
        known=await _known(db, context.org_id, target.pull_request_id),
        memory=await load_memory(db, context.org_id, target.repo_id),
    )


async def _known(
    db: AsyncSession, org_id: uuid.UUID, pull_request_id: uuid.UUID
) -> tuple[KnownFinding, ...]:
    """What was already raised on the PR. A fixed problem that came back may be raised again."""
    rows = await PRReviewFindingRepository(db, org_id=org_id).list_for_pr(pull_request_id)
    return tuple(
        KnownFinding(
            id=row.id,
            file=row.file,
            line=row.line,
            category=row.category,
            title=row.title,
            body=row.body,
            status=row.status if row.source == FindingSource.AI.value else "raised_by_a_person",
        )
        for row in rows
        if row.status != FindingStatus.FIXED.value
    )


async def _follow_head(db: AsyncSession, target: ReviewTarget, head_sha: str) -> None:
    """Record the commit actually fetched; it can be newer than the last webhook."""
    pr = await db.get(PullRequest, target.pull_request_id, populate_existing=True)
    if pr is not None and pr.head_sha != head_sha:
        pr.head_sha = head_sha
        await db.commit()


async def _carry_over(
    db: AsyncSession, target: ReviewTarget, last: PRReviewRun, head_sha: str
) -> None:
    """The change is line for line what was reviewed: the review and approval still hold."""
    pr = await db.get(PullRequest, target.pull_request_id, populate_existing=True)
    if pr is not None and pr.approved_sha is not None and pr.approved_sha == last.head_sha:
        pr.approved_sha = head_sha
        pr.review_status = PRReviewStatus.APPROVED
    last.head_sha = head_sha
    await db.commit()
    logger.info("code_review_unchanged", pr_number=target.number)


async def _note_failure(
    db: AsyncSession, context: ReviewContext, target: ReviewTarget, error: str
) -> None:
    """Record a review that stopped before it had a run, as when the fetch fails.

    Without the row, the PR would look unreviewed since its last commit, and the
    next review would be started again at once, forever.
    """
    runs = PRReviewRunRepository(db, org_id=context.org_id)
    latest = (await runs.latest_by_pr([target.pull_request_id])).get(target.pull_request_id)
    if latest is not None and latest.task_id == context.task_id:
        return
    pr = await db.get(PullRequest, target.pull_request_id)
    db.add(
        PRReviewRun(
            id=uuid.uuid4(),
            org_id=context.org_id,
            pull_request_id=target.pull_request_id,
            bud_id=target.bud_id,
            task_id=context.task_id,
            status=ReviewRunStatus.FAILED.value,
            round=latest.round + 1 if latest else 1,
            head_sha=(pr.head_sha if pr else None) or "",
            base_sha="",
            diff_hash="",
            error=error[:1000],
            finished_at=datetime.now(UTC),
        )
    )
    await db.commit()


async def _fail(db: AsyncSession, run_id: uuid.UUID, error: str, cost_usd: float) -> None:
    run = await db.get(PRReviewRun, run_id)
    if run is not None:
        run.status = ReviewRunStatus.FAILED.value
        run.error = error[:1000]
        run.cost_usd = cost_usd
        run.finished_at = datetime.now(UTC)
        await db.commit()


def _finish(run: PRReviewRun, outcome: ReviewOutcome) -> None:
    stats = outcome.stats
    run.status = ReviewRunStatus.COMPLETED.value
    run.finished_at = datetime.now(UTC)
    run.cost_usd = stats.cost_usd
    run.candidate_count = stats.candidates
    run.posted_count = len(outcome.findings)
    run.stats = {
        "reviewers": stats.reviewers,
        "failed_reviewers": stats.failed_reviewers,
        "verifiers": stats.verifiers,
        "failed_verifiers": stats.failed_verifiers,
        "rejected": stats.rejected,
        "held_back": stats.held_back_nits,
        "fixed": len(outcome.fixed),
    }


def _keep_plans(totals: ReviewTotals, target: ReviewTarget, outcome: ReviewOutcome) -> None:
    for plan, into in (
        (outcome.automation_test_plan, totals.automation_test_plans),
        (outcome.manual_test_plan, totals.manual_test_plans),
    ):
        if plan:
            into.append(f"### {target.repo_name}\n\n{plan}")
