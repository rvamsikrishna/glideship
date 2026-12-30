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

"""Reads one part of one repository and saves the problems that hold up."""

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.nightly_review import (
    NightlyProblem,
    NightlyReviewRun,
    NightlyRunStatus,
    ProblemStatus,
)
from app.models.organization import AIProvider, Organization
from app.models.pr_review_finding import FindingSeverity
from app.models.tracked_repository import TrackedRepository
from app.repositories.nightly_review import NightlyProblemRepository, NightlyRunRepository
from app.repositories.tracked_repository import TrackedRepoRepository
from app.schemas.code_review import NightlyReviewSettings
from app.services.agent_phase_support import phase_unsupported_reason
from app.services.claude_runner import ClaudeRunnerConfig
from app.services.code_review.agents import AgentPool, gather_named
from app.services.code_review.checkout import base_guidance, fetch_branch
from app.services.code_review.findings import (
    merge_duplicates,
    parse_findings,
    rank,
    without_known,
)
from app.services.code_review.subject import READ_ONLY_TOOLS
from app.services.code_review.types import (
    Finding,
    KnownFinding,
    ReviewError,
    ReviewStats,
    ReviewWorkspace,
)
from app.services.code_review.verify import verify_findings
from app.services.code_review.workspace import write_material
from app.services.delivery_settings import delivery_ai_enabled
from app.services.github_remote_refresh import refresh_origin_tokens
from app.services.nightly_review.areas import Area, pick_area
from app.services.nightly_review.prompts import (
    LENSES,
    area_brief,
    finder_prompt,
    verifier_prompt,
)
from app.services.nightly_review.source import list_files, open_checkout

logger = structlog.get_logger(__name__)

# A morning's list has to be short enough to go through.
MAX_PROBLEMS = 10
_VERIFIERS = 2
_MAX_TURNS = 60
_PROMPT_TITLES = 40


@dataclass(frozen=True)
class _Job:
    """What a run knows about its repository before it reads anything."""

    org_id: uuid.UUID
    run_id: uuid.UUID
    repo_id: uuid.UUID
    repo_name: str
    repo_path: str
    branch: str
    last_read: dict[str, date]
    known: tuple[KnownFinding, ...]
    config: ClaudeRunnerConfig


@dataclass
class _Result:
    """What the run read and found; filled in as it goes, so a failure keeps its cost."""

    head_sha: str | None = None
    area: Area | None = None
    problems: list[Finding] = field(default_factory=list)
    cost_usd: float = 0.0


async def ai_can_run(db: AsyncSession, org: Organization) -> bool:
    """Whether this org's AI is on and can read files."""
    provider = org.ai_provider or AIProvider.claude
    return phase_unsupported_reason(provider, "code_review") is None and await delivery_ai_enabled(
        db, org.id
    )


async def next_repo(
    db: AsyncSession, org_id: uuid.UUID, nightly: NightlyReviewSettings
) -> TrackedRepository | None:
    """The repository whose last turn is longest ago, out of those with a clone here."""
    repos = [
        repo
        for repo in await TrackedRepoRepository(db, org_id=org_id).list_active()
        if repo.path
        and (not nightly.repo_ids or repo.id in nightly.repo_ids)
        and Path(repo.path).is_dir()
    ]
    started = await NightlyRunRepository(db, org_id=org_id).last_started()
    never = datetime.min.replace(tzinfo=UTC)
    return min(repos, key=lambda r: (started.get(r.id, never), r.name), default=None)


async def read_one_part(org_id: uuid.UUID, run_id: uuid.UUID) -> None:
    """Do the work of a claimed run and record how it went. Raises nothing but cancellation."""
    result = _Result()
    error: str | None = None
    try:
        async with AsyncSessionLocal() as db:
            job = await _load(db, org_id, run_id)
            await refresh_origin_tokens(working_dirs=[job.repo_path], org_id=org_id, db=db)
        await _read(job, result)
    except ReviewError as exc:
        error = str(exc)
        logger.warning("nightly_review_failed", run_id=str(run_id), error=error[:300])
    except Exception:
        error = "It stopped on an unexpected error"
        logger.exception("nightly_review_crashed", run_id=str(run_id))
    async with AsyncSessionLocal() as db:
        await _save(db, org_id, run_id, result, error)
        await db.commit()


async def _load(db: AsyncSession, org_id: uuid.UUID, run_id: uuid.UUID) -> _Job:
    runs = NightlyRunRepository(db, org_id=org_id)
    run = await runs.get_by_id(run_id)
    repo = await db.get(TrackedRepository, run.repo_id) if run else None
    org = await db.get(Organization, org_id)
    if repo is None or org is None:
        raise ReviewError("The repository was removed")
    config = ClaudeRunnerConfig(
        max_turns=_MAX_TURNS, timeout_seconds=settings.bud_agents.timeout_seconds
    )
    if (org.ai_provider or AIProvider.claude) is AIProvider.claude:
        config = replace(config, builtin_tools=list(READ_ONLY_TOOLS))
    return _Job(
        org_id=org_id,
        run_id=run_id,
        repo_id=repo.id,
        repo_name=repo.name,
        repo_path=repo.path,
        branch=repo.main_branch or "main",
        last_read=await runs.last_read(repo.id),
        known=tuple(
            KnownFinding(
                id=row.id,
                file=row.file,
                line=row.line,
                category=row.category,
                title=row.title,
                body=row.body,
                status=row.status,
            )
            for row in await NightlyProblemRepository(db, org_id=org_id).for_repo(repo.id)
        ),
        config=config,
    )


async def _read(job: _Job, result: _Result) -> None:
    """Pick the files, put three reviewers on them, and check what they report."""
    head = result.head_sha = await fetch_branch(job.repo_path, job.branch)
    area = result.area = pick_area(await list_files(job.repo_path, head), job.last_read)
    if area is None:
        return
    async with open_checkout(job.repo_path, head) as workspace:
        pool = AgentPool(job.org_id, str(workspace.path), job.config)
        try:
            result.problems = await _find(pool, workspace, job, area)
        finally:
            result.cost_usd = pool.cost_usd


async def _find(
    pool: AgentPool, workspace: ReviewWorkspace, job: _Job, area: Area
) -> list[Finding]:
    files_path = write_material(workspace, "files.txt", "\n".join(area.files))
    rules = await base_guidance(job.repo_path, workspace.head_sha, area.files)
    rules_path = None
    if rules:
        text = "\n\n".join(f"##### {path}\n\n{body}" for path, body in rules)
        rules_path = write_material(workspace, "team-rules.md", text[:40_000])
    brief = area_brief(job.repo_name, files_path, rules_path)
    turned_down = _titles(job.known, ProblemStatus.DISMISSED)
    listed = _titles(job.known, ProblemStatus.OPEN) + _titles(job.known, ProblemStatus.PICKED_UP)
    prompts = [(lens.key, finder_prompt(lens, brief, turned_down, listed)) for lens in LENSES]
    answers = await gather_named(pool, prompts, expect="findings")
    answered = {name: answer for name, answer in answers.items() if answer is not None}
    if len(answered) * 2 <= len(LENSES):
        # The files would count as read when most of the reading never happened.
        raise ReviewError(pool.last_error or "The reviewers did not answer")
    reported = [f for name, a in answered.items() for f in parse_findings(a, name, workspace)]
    fresh = without_known(merge_duplicates(reported), job.known)
    if not fresh:
        return []
    confirmed = await verify_findings(
        pool,
        workspace,
        brief,
        fresh,
        verifiers=_VERIFIERS,
        stats=ReviewStats(),
        prompt=verifier_prompt,
    )
    important = [f for f in rank(confirmed) if f.severity is FindingSeverity.IMPORTANT]
    return important[:MAX_PROBLEMS]


def _titles(known: tuple[KnownFinding, ...], status: ProblemStatus) -> list[str]:
    rows = [f"{k.file}: {k.title}" for k in known if k.status == status.value]
    return rows[:_PROMPT_TITLES]


async def _save(
    db: AsyncSession, org_id: uuid.UUID, run_id: uuid.UUID, result: _Result, error: str | None
) -> None:
    run: NightlyReviewRun | None = await NightlyRunRepository(db, org_id=org_id).get_by_id(run_id)
    if run is None:
        return
    status = NightlyRunStatus.FAILED if error else NightlyRunStatus.COMPLETED
    run.status = status.value
    run.error = error[:1000] if error else None
    run.finished_at = datetime.now(UTC)
    run.head_sha = result.head_sha
    run.cost_usd = result.cost_usd
    run.found_count = len(result.problems)
    if result.area is not None:
        run.area = result.area.name[:500]
        run.files = list(result.area.files)
    for problem in result.problems:
        db.add(
            NightlyProblem(
                org_id=org_id,
                repo_id=run.repo_id,
                run_id=run.id,
                file=problem.file,
                line=problem.line,
                category=problem.category,
                title=problem.title,
                body=problem.body,
                evidence=problem.evidence or None,
                status=ProblemStatus.OPEN.value,
            )
        )
    logger.info("nightly_review_done", run_id=str(run_id), found=len(result.problems))
