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

"""Saves a finished review and posts it on the pull request."""

import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.pr_review_finding import (
    FindingSource,
    FindingStatus,
    PRReviewFinding,
)
from app.models.pr_review_run import PRReviewRun
from app.models.pull_request import PullRequest
from app.repositories.bud import BUDRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.services.code_review.comments import finding_comment, safe_text, split_inline, summary
from app.services.code_review.findings import fingerprint
from app.services.code_review.risk import risk_text
from app.services.code_review.types import Finding, ReviewOutcome, ReviewTarget, ReviewWorkspace
from app.services.github_app_auth import get_installation_token
from app.services.github_client import GitHubClient
from app.services.github_review_requests import GitHubReviewRequests

logger = structlog.get_logger(__name__)

AGENT_AUTHOR = "bodhiorchard-agent"


@dataclass(frozen=True)
class PublishedReview:
    """What happened when a review was posted."""

    posted_to_github: bool
    still_open: int


async def publish_review(
    db: AsyncSession,
    org_id: uuid.UUID,
    target: ReviewTarget,
    workspace: ReviewWorkspace,
    run: PRReviewRun,
    outcome: ReviewOutcome,
) -> PublishedReview:
    """Store the findings, then post them. A GitHub failure keeps what's stored."""
    repo = PRReviewFindingRepository(db, org_id=org_id)
    await repo.settle([f.id for f in outcome.fixed], FindingStatus.FIXED)
    earlier = await repo.list_for_pr(target.pull_request_id, source=FindingSource.AI)
    still_open = sum(row.status == FindingStatus.OPEN.value for row in earlier)
    rows = [_row(org_id, target, workspace, run, finding) for finding in outcome.findings]
    db.add_all(rows)
    await db.flush()
    await mirror_to_bud(db, org_id, target)
    # Committed before posting, so the webhook GitHub sends back finds the rows.
    await db.commit()

    org = await db.get(Organization, org_id)
    token = await get_installation_token(org) if org else None
    if not token:
        logger.warning("code_review_not_posted_no_token", pr_number=target.number)
        return PublishedReview(posted_to_github=False, still_open=still_open)
    pr = await db.get(PullRequest, target.pull_request_id)
    risk = (pr.risk_level, risk_text(pr)) if pr and pr.risk_level else None
    posted = await _post(token, target, workspace, outcome, still_open, risk)
    review_id = (posted or {}).get("id")
    if not isinstance(review_id, int):
        return PublishedReview(posted_to_github=False, still_open=still_open)
    run.github_review_id = review_id
    await _learn_comment_ids(token, target, review_id, rows)
    await mirror_to_bud(db, org_id, target, review_id=review_id)
    await db.commit()

    fixed_ids = {f.id for f in outcome.fixed}
    comment_ids = {
        row.github_comment_id
        for row in earlier
        if row.id in fixed_ids and row.github_comment_id is not None
    }
    await GitHubReviewRequests(token).resolve_threads(target.full_name, target.number, comment_ids)
    return PublishedReview(posted_to_github=True, still_open=still_open)


def _row(
    org_id: uuid.UUID,
    target: ReviewTarget,
    workspace: ReviewWorkspace,
    run: PRReviewRun,
    finding: Finding,
) -> PRReviewFinding:
    return PRReviewFinding(
        id=uuid.uuid4(),
        org_id=org_id,
        pull_request_id=target.pull_request_id,
        bud_id=target.bud_id,
        run_id=run.id,
        source=FindingSource.AI.value,
        fingerprint=fingerprint(finding),
        file=finding.file,
        line=finding.line,
        severity=finding.severity.value,
        category=finding.category,
        title=finding.title,
        body=finding.body,
        evidence=finding.evidence or None,
        status=FindingStatus.OPEN.value,
        head_sha=workspace.head_sha,
    )


async def _post(
    token: str,
    target: ReviewTarget,
    workspace: ReviewWorkspace,
    outcome: ReviewOutcome,
    still_open: int,
    risk: tuple[str, str | None] | None,
) -> dict[str, Any] | None:
    """Post one review with its inline comments; ``None`` when GitHub refused."""
    inline, rest = split_inline(outcome.findings, workspace)
    comments = [
        {"path": f.file, "line": f.line, "side": "RIGHT", "body": finding_comment(f)}
        for f in inline
    ]
    try:
        return await GitHubClient(token).create_pr_review(
            target.full_name,
            target.number,
            body=summary(outcome, rest, still_open, risk),
            comments=comments or None,
            commit_id=workspace.head_sha,
        )
    except Exception:
        logger.exception("code_review_post_failed", pr_number=target.number)
        return None


async def _learn_comment_ids(
    token: str, target: ReviewTarget, review_id: int, rows: list[PRReviewFinding]
) -> None:
    """Match GitHub's comment ids to our findings, to follow their threads later."""
    try:
        posted = await GitHubClient(token).get_review_comments(
            target.full_name, target.number, review_id
        )
    except Exception:
        logger.warning("code_review_comment_ids_failed", pr_number=target.number, exc_info=True)
        return
    waiting = list(rows)
    for comment in posted:
        line = comment.get("line") or comment.get("original_line")
        body = str(comment.get("body") or "")
        match = next(
            (
                row
                for row in waiting
                if row.file == comment.get("path")
                and row.line == line
                and safe_text(row.title)[:40] in body
            ),
            None,
        )
        if match is not None and isinstance(comment.get("id"), int):
            match.github_comment_id = comment["id"]
            waiting.remove(match)


async def mirror_to_bud(
    db: AsyncSession, org_id: uuid.UUID, target: ReviewTarget, *, review_id: int | None = None
) -> None:
    """Rewrite the BUD's copy of this PR's AI findings, which the Code Review tab counts."""
    bud = await BUDRepository(db, org_id=org_id).get_by_id_for_update(target.bud_id)
    if bud is None:
        return
    # The row lock re-reads nothing on its own: another session may have
    # added a person's comment while the review ran.
    await db.refresh(bud, ["code_review_comments"])
    rows = await PRReviewFindingRepository(db, org_id=org_id).list_for_pr(
        target.pull_request_id, source=FindingSource.AI
    )
    kept = [c for c in bud.code_review_comments or [] if not _is_ours(c, target)]
    bud.code_review_comments = kept + [_entry(row, target, review_id) for row in rows]
    await db.flush()


def _is_ours(entry: dict[str, Any], target: ReviewTarget) -> bool:
    return (
        entry.get("source") == "agent"
        and entry.get("repo") == target.repo_name
        and entry.get("pr_number") in (None, target.number)
    )


def _entry(row: PRReviewFinding, target: ReviewTarget, review_id: int | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "repo": target.repo_name,
        "file": row.file,
        "line": row.line or 0,
        "body": f"{row.title}\n\n{row.body}",
        "severity": row.severity,
        "author": AGENT_AUTHOR,
        "html_url": "",
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "is_summary": False,
        "source": "agent",
        "pr_number": target.number,
        "resolved": row.status != FindingStatus.OPEN.value,
    }
    if row.github_comment_id is not None:
        entry["github_comment_id"] = row.github_comment_id
    if review_id is not None:
        entry["review_id"] = review_id
    return entry
