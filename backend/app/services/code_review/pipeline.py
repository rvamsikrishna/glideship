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

"""One automated review: several reviewers, then verifiers, then a ranked result."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from app.models.pr_review_finding import FindingStatus
from app.services.code_review.agents import AgentPool, gather_named
from app.services.code_review.findings import (
    hold_back,
    merge_duplicates,
    parse_findings,
    rank,
    without_known,
)
from app.services.code_review.lenses import (
    REQUIREMENTS,
    SWEEP,
    Lens,
    lenses_for,
    risk_lens,
    sweeps,
    verifier_count,
)
from app.services.code_review.prompts import finder_prompt, pr_brief
from app.services.code_review.types import (
    Finding,
    KnownFinding,
    RepoMemory,
    ReviewDepth,
    ReviewError,
    ReviewOutcome,
    ReviewStats,
    ReviewTarget,
    ReviewWorkspace,
)
from app.services.code_review.verify import describe_reports, find_fixed, verify_findings
from app.services.code_review.workspace import write_material

logger = structlog.get_logger(__name__)

FIRST_ROUND_NITS = 5
MAX_POSTED = 25


@dataclass(frozen=True)
class ReviewBrief:
    """What a review knows before it starts."""

    target: ReviewTarget
    requirements: str
    guide: str
    depth: ReviewDepth
    round: int
    known: tuple[KnownFinding, ...] = ()
    memory: RepoMemory = RepoMemory()


async def run_review(
    pool: AgentPool, workspace: ReviewWorkspace, job: ReviewBrief
) -> ReviewOutcome:
    """Review the PR in ``workspace`` and return what should be posted."""
    stats = ReviewStats()
    if not workspace.chunks:
        return ReviewOutcome(findings=(), fixed=(), stats=stats, round=job.round)
    brief = pr_brief(job.target, workspace, job.requirements)
    open_before = [k for k in job.known if k.status == FindingStatus.OPEN.value]
    try:
        async with asyncio.TaskGroup() as group:
            checking = group.create_task(find_fixed(pool, workspace, brief, open_before))
            looking = group.create_task(_first_pass(pool, workspace, brief, job, stats))
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    candidates, answers = looking.result()
    if sweeps(job.depth, job.round):
        candidates += await _second_look(pool, workspace, brief, job, candidates, stats)

    fresh = without_known(merge_duplicates(candidates), job.known)
    stats.candidates = len(fresh)
    confirmed: list[Finding] = []
    if fresh:
        confirmed = await verify_findings(
            pool, workspace, brief, fresh, verifiers=verifier_count(job.depth), stats=stats
        )
    kept, stats.held_back_nits = hold_back(
        rank(confirmed),
        max_nits=FIRST_ROUND_NITS if job.round == 1 else 0,
        max_total=MAX_POSTED,
    )
    stats.cost_usd = pool.cost_usd
    plan = answers.get(REQUIREMENTS.key) or {}
    return ReviewOutcome(
        findings=tuple(kept),
        fixed=checking.result(),
        stats=stats,
        round=job.round,
        automation_test_plan=_plan_text(plan.get("automation_test_plan_md")),
        manual_test_plan=_plan_text(plan.get("manual_test_plan_md")),
        risk=answers.get(risk_lens(job.depth).key),
    )


async def _first_pass(
    pool: AgentPool,
    workspace: ReviewWorkspace,
    brief: str,
    job: ReviewBrief,
    stats: ReviewStats,
) -> tuple[list[Finding], dict[str, dict[str, Any] | None]]:
    """Every reviewer at once. Fails only when most of them did."""
    lenses = lenses_for(job.depth)
    prompts = [(lens.key, _prompt(lens, workspace, brief, job)) for lens in lenses]
    answers = await gather_named(pool, prompts, expect="findings")
    stats.reviewers = [lens.key for lens in lenses]
    stats.failed_reviewers = [name for name, answer in answers.items() if answer is None]
    if len(stats.failed_reviewers) * 2 >= len(lenses):
        # Half a review reads as a clean one to whoever opens the PR.
        raise ReviewError(pool.last_error or "The reviewers did not answer")
    return _collect(answers, workspace), answers


async def _second_look(
    pool: AgentPool,
    workspace: ReviewWorkspace,
    brief: str,
    job: ReviewBrief,
    candidates: Sequence[Finding],
    stats: ReviewStats,
) -> list[Finding]:
    """One more reviewer, told what the others found, looking for the rest."""
    reports = describe_reports(merge_duplicates(candidates))
    earlier = write_material(workspace, "first-pass.txt", reports)
    prompt = _prompt(SWEEP, workspace, brief, job, earlier=earlier)
    answer = await pool.ask(SWEEP.key, prompt, expect="findings")
    stats.reviewers.append(SWEEP.key)
    if answer is None:
        stats.failed_reviewers.append(SWEEP.key)
    return _collect({SWEEP.key: answer}, workspace)


def _prompt(
    lens: Lens,
    workspace: ReviewWorkspace,
    brief: str,
    job: ReviewBrief,
    *,
    earlier: str | None = None,
) -> str:
    return finder_prompt(
        lens,
        brief,
        guide=job.guide,
        memory=job.memory,
        known=job.known,
        incremental=workspace.incremental,
        earlier=earlier,
        with_test_plan=lens is REQUIREMENTS,
        with_risk=lens is risk_lens(job.depth),
    )


def _collect(
    answers: dict[str, dict[str, Any] | None], workspace: ReviewWorkspace
) -> list[Finding]:
    return [
        finding
        for name, answer in answers.items()
        if answer is not None
        for finding in parse_findings(answer, name, workspace)
    ]


def _plan_text(raw: object) -> str:
    return raw.strip()[:8000] if isinstance(raw, str) else ""
