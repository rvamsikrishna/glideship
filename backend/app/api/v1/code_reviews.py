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

"""Code review: reviewers, settings, history, progress and missed bugs."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.deps import get_current_user, get_db, require_permissions
from app.models.pr_review_miss import MissStatus
from app.models.user import User
from app.repositories.bud import BUDRepository
from app.repositories.organization import OrganizationRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.pr_review_miss import PRReviewMissRepository
from app.repositories.tracked_repository import TrackedRepoRepository
from app.schemas.code_review import (
    BudReviewActivityRead,
    CodeReviewSettings,
    MissDecision,
    MissRead,
    NightlyReviewSettings,
    PersonOption,
    PersonReviewProgressRead,
    RepoReviewersUpdate,
    ReviewerOption,
    TeamReviewOverviewRead,
)
from app.services.code_review.activity import bud_review_activity
from app.services.code_review.insights import people_visible_to, person_progress, team_overview
from app.services.org_settings import get_code_review_settings

router = APIRouter(tags=["code-reviews"])

_VIEW = Depends(require_permissions("buds:view"))
_CONFIGURE = Depends(require_permissions("settings:edit"))


@router.get("/settings", dependencies=[_VIEW])
async def read_settings(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> CodeReviewSettings:
    """When a reviewer counts as busy, and how deep the automated review goes."""
    org = await OrganizationRepository(db).get_for_user(current_user)
    return get_code_review_settings(org.config)


@router.put("/settings", dependencies=[_CONFIGURE])
async def update_settings(
    body: CodeReviewSettings,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CodeReviewSettings:
    """Change the org's code review settings."""
    await _check_nightly(db, current_user.org_id, body.nightly)
    org = await OrganizationRepository(db).get_for_user(current_user)
    org.config = {**(org.config or {}), "code_review": body.model_dump(mode="json")}
    flag_modified(org, "config")
    await db.flush()
    return body


async def _check_nightly(
    db: AsyncSession, org_id: uuid.UUID, nightly: NightlyReviewSettings
) -> None:
    """Refuse a nightly review whose findings would reach nobody."""
    if not nightly.enabled:
        return
    people = set(nightly.recipient_ids)
    if not people:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose who gets the nightly problems")
    members = await PRReviewAssignmentRepository(db, org_id=org_id).active_members(people)
    if people - members.keys():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Recipients must be active members")
    repos = await TrackedRepoRepository(db, org_id=org_id).list_in_org_by_ids(nightly.repo_ids)
    if set(nightly.repo_ids) - {repo.id for repo in repos}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Repository not found")


@router.get("/reviewer-options", dependencies=[_CONFIGURE])
async def list_reviewer_options(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> list[ReviewerOption]:
    """Members who can be picked. Someone with no GitHub username can't be asked there."""
    members = await PRReviewAssignmentRepository(db, org_id=current_user.org_id).list_members()
    return [
        ReviewerOption(id=user.id, name=user.name, has_github=bool(user.github_username))
        for user in members
    ]


@router.put("/repos/{repo_id}/reviewers", dependencies=[_CONFIGURE])
async def update_repo_reviewers(
    repo_id: uuid.UUID,
    body: RepoReviewersUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RepoReviewersUpdate:
    """Set who reviews a repository's pull requests."""
    repo = await TrackedRepoRepository(db, org_id=current_user.org_id).get_by_id(repo_id)
    if repo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found")
    primary, secondary = body.primary_reviewer_id, body.secondary_reviewer_id
    if secondary is not None and primary is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose a primary reviewer first")
    if body.second_approval and primary is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Two approvals need a primary reviewer")
    if primary is not None and primary == secondary:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose two different people")
    chosen = {user_id for user_id in (primary, secondary) if user_id is not None}
    members = await PRReviewAssignmentRepository(db, org_id=current_user.org_id).active_members(
        chosen
    )
    if chosen - members.keys():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Reviewers must be active members")
    repo.primary_reviewer_id = primary
    repo.secondary_reviewer_id = secondary
    repo.second_approval = body.second_approval
    repo.risk_paths = body.risk_paths
    await db.flush()
    return body


@router.get("/buds/{bud_id}/activity", dependencies=[_VIEW])
async def read_bud_activity(
    bud_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BudReviewActivityRead:
    """The review history of the BUD's pull requests."""
    if await BUDRepository(db, org_id=current_user.org_id).get_by_id(bud_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="BUD not found")
    return await bud_review_activity(db, current_user.org_id, bud_id)


@router.get("/overview", dependencies=[_VIEW])
async def read_team_overview(
    days: int = Query(default=90, ge=7, le=365),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TeamReviewOverviewRead:
    """Review numbers for the whole team, naming nobody."""
    return await team_overview(db, current_user.org_id, days)


@router.get("/people", dependencies=[_VIEW])
async def list_people(
    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> list[PersonOption]:
    """Whose progress the caller may open: their own, and their reports'."""
    return await people_visible_to(db, current_user.org_id, current_user.id)


@router.get("/people/{user_id}", dependencies=[_VIEW])
async def read_person(
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PersonReviewProgressRead:
    """One person's progress, for them and their manager only."""
    visible = await people_visible_to(db, current_user.org_id, current_user.id)
    person = next((p for p in visible if p.user_id == user_id), None)
    if person is None:
        # The same answer whether or not the person exists.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only this person and their manager can see this",
        )
    return await person_progress(db, current_user.org_id, person)


@router.get("/misses", dependencies=[_VIEW])
async def list_misses(
    state: MissStatus = Query(default=MissStatus.SUGGESTED, alias="status"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MissRead]:
    """Bugs a review may have let through."""
    rows = await PRReviewMissRepository(db, org_id=current_user.org_id).list_with_context(state)
    return [
        MissRead(
            id=miss.id,
            bug_id=bug.id,
            bug_number=bug.bug_number,
            bug_title=bug.title,
            pr_number=pr.github_pr_number,
            pr_url=pr.html_url,
            repo_name=pr.github_repo_full_name.split("/")[-1],
            category=miss.category,
            explanation=miss.explanation,
            status=miss.status,
            created_at=miss.created_at,
        )
        for miss, bug, pr in rows
    ]


@router.post(
    "/misses/{miss_id}/decide",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permissions("buds:edit"))],
)
async def decide_miss(
    miss_id: uuid.UUID,
    body: MissDecision,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Agree or not that the review should have caught the bug. Agreed ones teach later reviews."""
    miss = await PRReviewMissRepository(db, org_id=current_user.org_id).get_by_id(miss_id)
    if miss is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    miss.status = (MissStatus.CONFIRMED if body.confirmed else MissStatus.REJECTED).value
    miss.decided_by_id = current_user.id
    miss.decided_at = datetime.now(UTC)
    await db.flush()
