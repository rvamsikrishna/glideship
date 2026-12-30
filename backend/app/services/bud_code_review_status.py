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

"""Code Review tab status aggregator.

Builds the per-impacted-repo view (PR state + comment count) shown on the
Code Review tab. The frontend uses this to display the PR status board and
decide whether to show the Override CTA.
"""

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bud import BUDDocument
from app.models.bud_agent_task import AgentTaskStatus
from app.models.pull_request import PRReviewStatus, PRState, PullRequest
from app.repositories.bud_agent_task import BUDAgentTaskRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pr_review_run import PRReviewRunRepository
from app.repositories.pull_request import PullRequestRepository
from app.schemas.bud_code_review import (
    GENERIC_PARSE_FAILURE_MESSAGE,
    PARSE_FAILURE_MESSAGES,
    TASK_FAILED_MESSAGE,
    CodeReviewRunStatus,
)
from app.services.code_review.approval import (
    NO_REVIEWER_KEY,
    approval_states,
    current_approvers,
)
from app.services.code_review.risk import risk_text

# task_type used by ``create_agent_task_for_stage`` for the code-review
# stage skill. Mirrors the value stored on ``BUDAgentTask.task_type``.
_CODE_REVIEW_TASK_TYPE = "code_review"

# An OPEN PR is the most informative state for "what's still in progress",
# so it should never be hidden by a later CLOSED/MERGED PR on the same repo.
# MERGED beats CLOSED because a merged PR is the positive outcome of review,
# while CLOSED-without-merge is a discarded attempt.
_PR_STATE_PRIORITY: dict[PRState, int] = {
    PRState.OPEN: 0,
    PRState.MERGED: 1,
    PRState.CLOSED: 2,
}


async def get_pr_status_summary(
    db: AsyncSession,
    org_id: uuid.UUID,
    bud: BUDDocument,
) -> list[dict[str, Any]]:
    """Return per-impacted-repo PR status + comment count for the Code Review tab.

    For each repo in ``bud.impacted_repos``, looks up the most recent PR linked
    to this BUD (if any) and counts comments in ``bud.code_review_comments``
    that belong to the repo. Returns one dict per impacted repo with keys:

    - ``repo_id``: str — UUID of the tracked repo
    - ``repo_name``: str — short repo name
    - ``pr_number``: int | None — GitHub PR number, or ``None`` if no PR raised
    - ``pr_state``: str — ``not_raised`` | ``open`` | ``merged`` | ``closed``
    - ``pr_url``: str | None — PR HTML URL, or ``None`` if no PR raised
    - ``comment_count``: int — count of entries in ``bud.code_review_comments``
      whose ``repo`` matches ``repo_name``

    Returns an empty list if the BUD has no impacted repos.
    """
    impacted_repos = bud.impacted_repos or []
    if not impacted_repos:
        return []

    pr_repo = PullRequestRepository(db, org_id=org_id)
    prs = await pr_repo.list_for_bud(bud.id)

    # Collapse multiple PRs per repo by state priority (OPEN > MERGED > CLOSED).
    # Ties broken by list_for_bud's newest-first ordering. An open PR is never
    # hidden by a subsequently-created merged or closed PR on the same repo.
    pr_by_repo_id: dict[str, PullRequest] = {}
    for pr in prs:
        if pr.repo_id is None:
            continue
        key = str(pr.repo_id)
        existing = pr_by_repo_id.get(key)
        if existing is None or _PR_STATE_PRIORITY[pr.state] < _PR_STATE_PRIORITY[existing.state]:
            pr_by_repo_id[key] = pr

    # Count comments per repo name, split by resolution state. ``total`` is
    # every stored entry; ``unresolved`` excludes those marked
    # ``resolved: true`` by the ``pull_request_review_thread`` webhook. The
    # badge in the Code Review tab uses ``unresolved`` so it drops to zero
    # once a reviewer has resolved every thread on GitHub — matching the
    # human-visible state without losing the history of past comments.
    total_counts: dict[str, int] = {}
    unresolved_counts: dict[str, int] = {}
    for c in bud.code_review_comments or []:
        repo_name = c.get("repo")
        if not repo_name:
            continue
        total_counts[repo_name] = total_counts.get(repo_name, 0) + 1
        if not c.get("resolved"):
            unresolved_counts[repo_name] = unresolved_counts.get(repo_name, 0) + 1

    shown = list(pr_by_repo_id.values())
    reviews = await _review_fields(db, org_id, shown)
    result: list[dict[str, Any]] = []
    for ir in impacted_repos:
        repo_id = str(ir.get("repo_id", ""))
        repo_name = ir.get("repo_name", "")
        matched_pr: PullRequest | None = pr_by_repo_id.get(repo_id)

        if matched_pr is not None:
            pr_state = matched_pr.state.value
            pr_number: int | None = matched_pr.github_pr_number
            pr_url: str | None = matched_pr.html_url
        else:
            pr_state = "not_raised"
            pr_number = None
            pr_url = None

        unresolved = unresolved_counts.get(repo_name, 0)
        total = total_counts.get(repo_name, 0)
        result.append(
            {
                "repo_id": repo_id,
                "repo_name": repo_name,
                "pr_number": pr_number,
                "pr_state": pr_state,
                "pr_url": pr_url,
                # ``comment_count`` is the badge number (unresolved only).
                # ``total_comment_count`` and ``resolved_comment_count`` let
                # the UI render "X resolved / Y total" if it wants to.
                "comment_count": unresolved,
                "total_comment_count": total,
                "resolved_comment_count": total - unresolved,
                **(reviews[matched_pr.id] if matched_pr is not None else {}),
            }
        )

    return result


def ready_for_testing(repo_statuses: list[dict[str, Any]]) -> bool:
    """Whether every impacted repo's PR is merged and nothing about it is left to settle.

    It has the approvals it needs, and every important problem the AI found was
    fixed or closed with a reason.
    """
    return bool(repo_statuses) and all(
        row["pr_state"] == PRState.MERGED.value
        and (row["approved"] or not row["approval_required"])
        and not row["open_problems"]
        for row in repo_statuses
    )


async def _review_fields(
    db: AsyncSession, org_id: uuid.UUID, prs: list[PullRequest]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Who reviews each PR, how the automated review went, and whether it's approved."""
    ids = [pr.id for pr in prs]
    states = await approval_states(db, org_id, prs)
    assignment_repo = PRReviewAssignmentRepository(db, org_id=org_id)
    assignments = await assignment_repo.by_pr(ids)
    runs = await PRReviewRunRepository(db, org_id=org_id).latest_by_pr(ids)
    holding = await PRReviewFindingRepository(db, org_id=org_id).holding(ids)
    approvers = {pr.id: [who for who in current_approvers(pr) if who] for pr in prs}
    names = await assignment_repo.names(
        {a.reviewer_id for asked in assignments.values() for a in asked if a.reviewer_id}
        | {who for given in approvers.values() for who in given}
    )
    fields: dict[uuid.UUID, dict[str, Any]] = {}
    for pr in prs:
        state = states[pr.id]
        run = runs.get(pr.id)
        # Whoever hasn't approved yet, out of as many people as are needed.
        waiting = [
            a
            for a in assignments.get(pr.id, [])
            if a.place <= max(state.needed, 1)
            and a.reviewer_id in names
            and a.reviewer_id not in approvers[pr.id]
        ]
        missing = (pr.metadata_ or {}).get(NO_REVIEWER_KEY)
        fields[pr.id] = {
            "pull_request_id": pr.id,
            "risk_level": pr.risk_level,
            "risk_reason": risk_text(pr),
            "open_problems": len(holding.get(pr.id, [])),
            "approval_required": state.required,
            "approvals_needed": state.needed,
            "approvals_given": state.given,
            "approved": state.approved,
            "approved_by": _listed(names[who] for who in approvers[pr.id] if who in names),
            "changes_requested": pr.review_status == PRReviewStatus.CHANGES_REQUESTED,
            "reviewer_name": _listed(names[a.reviewer_id] for a in waiting if a.reviewer_id),
            "reviewer_slot": waiting[0].slot if len(waiting) == 1 else None,
            "reviewer_reason": "; ".join(a.reason for a in waiting) or None,
            "no_reviewer_reason": missing if not state.approved else None,
            "ai_review": run.status if run else None,
            "ai_findings": run.posted_count if run else 0,
            "ai_error": run.error if run else None,
        }
    return fields


def _listed(names: Iterable[str]) -> str | None:
    """ "Rita and Sam", or ``None`` for nobody."""
    return " and ".join(names) or None


async def get_last_run_status(
    db: AsyncSession,
    org_id: uuid.UUID,
    bud_id: uuid.UUID,
) -> tuple[CodeReviewRunStatus, str | None]:
    """Return the last code-review task's status + a banner message.

    Maps the most recent ``code_review`` agent task on the BUD to a
    ``CodeReviewRunStatus`` and, when the run failed, a typed
    user-facing message that explains *why* and what to do. Used by the
    Code Review tab to render an alert above the per-repo PR list when
    the agent produced no output.

    Returns ``("never_run", None)`` if no task exists for this BUD.
    """
    task_repo = BUDAgentTaskRepository(db, org_id=org_id)
    task = await task_repo.get_latest_for_type(bud_id, _CODE_REVIEW_TASK_TYPE)
    if task is None:
        return "never_run", None

    if task.status in (AgentTaskStatus.PENDING, AgentTaskStatus.RUNNING):
        return "running", None

    if task.status == AgentTaskStatus.FAILED:
        return "failed", TASK_FAILED_MESSAGE

    # COMPLETED — the parser may still have failed; the handler stores
    # parse_ok=False with a typed reason in result_summary in that case.
    summary = task.result_summary or {}
    parse_ok = summary.get("parse_ok", True)
    if parse_ok:
        return "ok", None

    reason_raw = summary.get("parse_failure_reason")
    reason = reason_raw if isinstance(reason_raw, str) else ""
    message = PARSE_FAILURE_MESSAGES.get(reason, GENERIC_PARSE_FAILURE_MESSAGE)
    return "parse_failed", message
