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

"""The review history of each pull request on a BUD."""

import uuid
from collections import defaultdict

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_finding import (
    FindingSeverity,
    FindingSource,
    FindingStatus,
    PRReviewFinding,
)
from app.models.pr_review_run import PRReviewRun
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pr_review_run import PRReviewRunRepository
from app.repositories.pull_request import PullRequestRepository
from app.schemas.code_review import BudReviewActivityRead, PullRequestReviewRead, ReviewCounts


async def bud_review_activity(
    db: AsyncSession, org_id: uuid.UUID, bud_id: uuid.UUID
) -> BudReviewActivityRead:
    """Every pull request on the BUD, newest first, with who did what and when."""
    prs = await PullRequestRepository(db, org_id=org_id).list_for_bud(bud_id)
    people = PRReviewAssignmentRepository(db, org_id=org_id)
    assignments = await people.by_pr([pr.id for pr in prs])
    names = await people.names(
        {pr.author_user_id for pr in prs if pr.author_user_id}
        | {a.reviewer_id for a in assignments.values() if a.reviewer_id}
    )
    runs: dict[uuid.UUID, list[PRReviewRun]] = defaultdict(list)
    for run in await PRReviewRunRepository(db, org_id=org_id).list_for_bud(bud_id):
        runs[run.pull_request_id].append(run)
    findings: dict[uuid.UUID, list[PRReviewFinding]] = defaultdict(list)
    for finding in await PRReviewFindingRepository(db, org_id=org_id).list_for_bud(bud_id):
        findings[finding.pull_request_id].append(finding)

    rows = []
    for pr in prs:
        assignment = assignments.get(pr.id)
        latest = runs[pr.id][-1] if runs[pr.id] else None
        author = names.get(pr.author_user_id) if pr.author_user_id else None
        reviewer = (
            names.get(assignment.reviewer_id) if assignment and assignment.reviewer_id else None
        )
        rows.append(
            PullRequestReviewRead(
                pr_number=pr.github_pr_number,
                pr_url=pr.html_url,
                pr_title=pr.title,
                repo_name=pr.github_repo_full_name.split("/")[-1],
                pr_state=pr.state.value,
                author_name=author or pr.author_github_login,
                opened_at=pr.created_at,
                ai_rounds=len(runs[pr.id]),
                ai_status=latest.status if latest else None,
                ai_finished_at=latest.finished_at if latest else None,
                reviewer_name=reviewer,
                reviewer_slot=assignment.slot if assignment else None,
                assignment_reason=assignment.reason if assignment else None,
                requested_at=assignment.requested_at if assignment else None,
                first_response_at=assignment.first_response_at if assignment else None,
                approved_at=pr.approved_at if pr.approved_sha == pr.head_sha else None,
                merged_at=pr.merged_at,
                findings=_count(findings[pr.id]),
            )
        )
    return BudReviewActivityRead(pull_requests=rows)


def _count(findings: list[PRReviewFinding]) -> ReviewCounts:
    return ReviewCounts(
        ai=sum(f.source == FindingSource.AI.value for f in findings),
        human=sum(f.source == FindingSource.HUMAN.value for f in findings),
        important=sum(f.severity == FindingSeverity.IMPORTANT.value for f in findings),
        fixed=sum(f.status == FindingStatus.FIXED.value for f in findings),
        dismissed=sum(f.status == FindingStatus.DISMISSED.value for f in findings),
        open=sum(f.status == FindingStatus.OPEN.value for f in findings),
    )
