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

"""Code review decisions people make: a change's risk, an open problem, a nightly one."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, get_db, require_permissions
from app.core.permission_deps import PermissionSet, get_permission_set
from app.models.nightly_review import NightlyProblem, ProblemStatus
from app.models.organization import Organization
from app.models.pr_review_finding import FindingSource, FindingStatus
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.repositories.bud import BUDRepository
from app.repositories.nightly_review import NightlyProblemRepository
from app.repositories.organization import OrganizationRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pull_request import PullRequestRepository
from app.schemas.code_review import (
    NightlyPickUpRead,
    NightlyReviewRead,
    OpenProblemRead,
    ProblemClose,
    RiskUpdate,
)
from app.services.code_review.closing import close_problem, open_problems
from app.services.code_review.risk_change import RiskChangeError, change_risk
from app.services.nightly_review.decisions import dismiss, pick_up, waiting_list
from app.services.org_settings import get_code_review_settings

router = APIRouter(tags=["code-reviews"])

_VIEW = Depends(require_permissions("buds:view"))
_EDIT = Depends(require_permissions("buds:edit"))
_CONFIGURE = "settings:edit"


@router.put(
    "/pull-requests/{pull_request_id}/risk",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_EDIT],
)
async def update_risk(
    pull_request_id: uuid.UUID,
    body: RiskUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Set how risky a pull request is, with a reason. Not for the person who wrote it."""
    pr = await PullRequestRepository(db, org_id=current_user.org_id).get_by_id(pull_request_id)
    org = await db.get(Organization, current_user.org_id)
    if pr is None or org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pull request not found")
    try:
        await change_risk(db, org, pr, current_user, body.level, body.reason)
    except RiskChangeError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


@router.get("/buds/{bud_id}/open-problems", dependencies=[_VIEW])
async def list_open_problems(
    bud_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[OpenProblemRead]:
    """Important problems the AI found that still keep the BUD in code review."""
    if await BUDRepository(db, org_id=current_user.org_id).get_by_id(bud_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "BUD not found")
    return await open_problems(db, current_user.org_id, bud_id)


@router.post(
    "/open-problems/{finding_id}/close",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_EDIT],
)
async def close_open_problem(
    finding_id: uuid.UUID,
    body: ProblemClose,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Close a problem without a fix. The reason is kept and posted on GitHub."""
    org_id = current_user.org_id
    finding = await PRReviewFindingRepository(db, org_id=org_id).get_by_id(finding_id)
    pr = (
        await PullRequestRepository(db, org_id=org_id).get_by_id(finding.pull_request_id)
        if finding is not None and finding.source == FindingSource.AI.value
        else None
    )
    if finding is None or pr is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Problem not found")
    if finding.status == FindingStatus.FIXED.value or finding.resolution_note:
        raise HTTPException(status.HTTP_409_CONFLICT, "This problem is already settled")
    await close_problem(db, finding, pr, current_user, body.reason)


async def _on_nightly_list(
    current_user: User = Depends(get_current_user),
    permissions: PermissionSet = Depends(get_permission_set),
    db: AsyncSession = Depends(get_db),
) -> bool:
    """Whether the caller gets the nightly problems, or runs the settings that say who does."""
    if permissions.has_any([_CONFIGURE]):
        return True
    config = await OrganizationRepository(db).get_config(current_user.org_id)
    return current_user.id in get_code_review_settings(config).nightly.recipient_ids


@router.get("/nightly", dependencies=[_VIEW])
async def read_nightly(
    current_user: User = Depends(get_current_user),
    on_list: bool = Depends(_on_nightly_list),
    db: AsyncSession = Depends(get_db),
) -> NightlyReviewRead:
    """Older problems waiting for a decision.

    They can be unfixed security holes, so nobody else in the org sees them.
    """
    if not on_list:
        return NightlyReviewRead(can_decide=False)
    return await waiting_list(db, current_user.org_id)


async def _undecided(
    problem_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    on_list: bool = Depends(_on_nightly_list),
    db: AsyncSession = Depends(get_db),
) -> NightlyProblem:
    """The problem in the path, locked, if the caller may still decide on it."""
    repo = NightlyProblemRepository(db, org_id=current_user.org_id)
    problem = await repo.lock(problem_id) if on_list else None
    if problem is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Problem not found")
    if problem.status != ProblemStatus.OPEN.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Someone already decided on this problem")
    return problem


@router.post("/nightly/{problem_id}/pick-up", dependencies=[_VIEW])
async def pick_up_problem(
    problem: NightlyProblem = Depends(_undecided),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NightlyPickUpRead:
    """Take a problem on: it becomes a bug assigned to the caller."""
    repo = await db.get(TrackedRepository, problem.repo_id)
    bug = await pick_up(db, problem, repo, current_user)
    return NightlyPickUpRead(bug_id=bug.id, bug_number=bug.bug_number)


@router.post(
    "/nightly/{problem_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_VIEW],
)
async def dismiss_problem(
    body: ProblemClose,
    problem: NightlyProblem = Depends(_undecided),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Turn a problem down, with a reason. Later nights won't raise it again."""
    await dismiss(db, problem, current_user, body.reason)
