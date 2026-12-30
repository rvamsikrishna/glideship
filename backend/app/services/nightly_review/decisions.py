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

"""What people do with a nightly problem: take it on as a bug, or turn it down."""

import uuid
from datetime import UTC, datetime
from urllib.parse import quote

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bug import Bug, BugSeverity, BugStatus, BugType
from app.models.nightly_review import NightlyProblem, ProblemStatus
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.repositories.bug import BugRepository
from app.repositories.nightly_review import NightlyProblemRepository, NightlyRunRepository
from app.schemas.code_review import NightlyProblemRead, NightlyReviewRead, NightlyRunRead
from app.services.bug_linker import embed_and_link_bug

logger = structlog.get_logger(__name__)

_SERIOUS = ("security", "data_loss")
_RUNS_SHOWN = 3


async def waiting_list(db: AsyncSession, org_id: uuid.UUID) -> NightlyReviewRead:
    """Everything nobody has decided on yet, and how the last nights went."""
    rows = await NightlyProblemRepository(db, org_id=org_id).undecided()
    runs = await NightlyRunRepository(db, org_id=org_id).recent(_RUNS_SHOWN)
    return NightlyReviewRead(
        can_decide=True,
        problems=[
            NightlyProblemRead(
                id=problem.id,
                repo_name=repo.name,
                file=problem.file,
                line=problem.line,
                url=code_url(repo, problem, sha),
                category=problem.category,
                title=problem.title,
                body=problem.body,
                created_at=problem.created_at,
            )
            for problem, repo, sha in rows
        ],
        last_runs=[
            NightlyRunRead(
                night=run.night,
                repo_name=repo_name,
                area=run.area,
                file_count=len(run.files),
                status=run.status,
                found_count=run.found_count,
                error=run.error,
            )
            for run, repo_name in runs
        ],
    )


def code_url(repo: TrackedRepository, problem: NightlyProblem, sha: str | None) -> str | None:
    """The line on GitHub as it was when it was read, so the link stays right."""
    if not repo.github_repo_full_name or not sha:
        return None
    line = f"#L{problem.line}" if problem.line else ""
    return (
        f"https://github.com/{repo.github_repo_full_name}/blob/{sha}/{quote(problem.file)}{line}"
    )


async def pick_up(
    db: AsyncSession, problem: NightlyProblem, repo: TrackedRepository | None, person: User
) -> Bug:
    """Make the problem a bug assigned to whoever took it on."""
    bugs = BugRepository(db, org_id=problem.org_id)
    place = problem.file + (f":{problem.line}" if problem.line else "")
    repo_name = repo.name if repo else ""
    where = f"Found by the nightly code check in {repo_name}: {place}"
    bug = await bugs.create(
        Bug(
            org_id=problem.org_id,
            bug_number=await bugs.next_bug_number(),
            title=problem.title,
            description=f"{problem.body}\n\n{where}",
            severity=BugSeverity.HIGH if problem.category in _SERIOUS else BugSeverity.MEDIUM,
            status=BugStatus.OPEN,
            bug_type=BugType.PRODUCTION,
            module=repo_name or None,
            reporter_id=person.id,
            assignee_id=person.id,
        )
    )
    bug_id, number = bug.id, bug.bug_number
    try:
        # A failed lookup only costs the link, never the bug.
        async with db.begin_nested():
            await embed_and_link_bug(db, problem.org_id, bug)
    except Exception:
        logger.warning("nightly_bug_link_failed", bug_id=str(bug_id), exc_info=True)
    _decide(problem, ProblemStatus.PICKED_UP, person)
    problem.bug_id = bug_id
    await db.flush()
    await db.refresh(bug)
    logger.info("nightly_problem_picked_up", bug_number=number)
    return bug


async def dismiss(db: AsyncSession, problem: NightlyProblem, person: User, reason: str) -> None:
    """Turn the problem down. Later nights won't raise it again."""
    _decide(problem, ProblemStatus.DISMISSED, person)
    problem.decision_note = reason
    await db.flush()


def _decide(problem: NightlyProblem, status: ProblemStatus, person: User) -> None:
    problem.status = status.value
    problem.decided_by_id = person.id
    problem.decided_at = datetime.now(UTC)
