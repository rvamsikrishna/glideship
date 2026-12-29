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

"""The risk level kept on each pull request.

The level is the highest of the file rules (:mod:`risk_rules`) and the AI's own
judgement, and only goes up as commits arrive. A person can set another level
with a reason; that holds until a later push gives a new reason for a higher one.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.pull_request import PullRequest
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.services.code_review.patch import parse_diff
from app.services.code_review.risk_rules import RiskLevel, RiskReason, assess
from app.services.github_app_auth import get_installation_token
from app.services.github_client import GitHubClient

logger = structlog.get_logger(__name__)

AI_REASON = "ai"
_MAX_FILES = 300


def note_risk(pr: PullRequest, reasons: Sequence[RiskReason], sha: str) -> None:
    """Add what this commit's change says about its risk."""
    before = pr.risk or {}
    merged = {r["key"]: r for r in before.get("reasons", [])}
    for reason in reasons:
        merged[reason.key] = _combine(merged.get(reason.key), reason)
    record: dict[str, Any] = {"sha": sha, "reasons": list(merged.values())}
    chosen = before.get("set")
    if chosen and not _outgrown(chosen, record["reasons"]):
        record["set"] = chosen
    _store(pr, record)


def set_risk(pr: PullRequest, level: RiskLevel, person: User, reason: str) -> None:
    """Record the level a person decided on, and what they knew when they did."""
    before = pr.risk or {}
    reasons = before.get("reasons", [])
    record = {
        "sha": before.get("sha"),
        "reasons": reasons,
        "set": {
            "level": level.value,
            "by_id": str(person.id),
            "by": person.name,
            "reason": reason,
            "at": datetime.now(UTC).isoformat(),
            "knew": {r["key"]: r["files"] for r in reasons},
        },
    }
    _store(pr, record)


def risk_text(pr: PullRequest) -> str | None:
    """Why the pull request has its level, in a sentence or two."""
    risk = pr.risk or {}
    if chosen := risk.get("set"):
        return f"Set by {chosen['by']}: {chosen['reason']}"
    reasons = [r for r in risk.get("reasons", []) if r["level"] == pr.risk_level]
    return ". ".join(_reason_text(r) for r in reasons) or None


async def ensure_risk(db: AsyncSession, org: Organization, pr: PullRequest) -> None:
    """Work the level out from GitHub's copy of the diff if no review has. Commits.

    A review does it as it reads the change. This is for when there was none,
    or the last commits were merged before one ran.
    """
    if pr.head_sha is None or (pr.risk or {}).get("sha") == pr.head_sha:
        return
    head, full_name, number = pr.head_sha, pr.github_repo_full_name, pr.github_pr_number
    token = await get_installation_token(org)
    await db.commit()
    diff = await GitHubClient(token).get_pr_diff(full_name, number) if token else None
    if not diff:
        logger.info("code_review_risk_unknown", pr_number=number)
        return
    await db.refresh(pr)
    if pr.head_sha != head:
        return
    repo = await db.get(TrackedRepository, pr.repo_id) if pr.repo_id else None
    note_risk(pr, assess(parse_diff(diff), repo.risk_paths if repo else ()), head)
    await db.commit()


def parse_ai_risk(answer: dict[str, Any] | None) -> RiskReason | None:
    """The level a reviewer gave the change, if it gave one we know."""
    raw = (answer or {}).get("risk")
    if not isinstance(raw, dict):
        return None
    try:
        level = RiskLevel(str(raw.get("level", "")).strip().lower())
    except ValueError:
        return None
    text = " ".join(str(raw.get("reason") or "").split())[:200].rstrip(".")
    return RiskReason(AI_REASON, level, text or "The AI reviewer's judgement")


def _combine(old: dict[str, Any] | None, new: RiskReason) -> dict[str, Any]:
    files = dict.fromkeys([*(old or {}).get("files", []), *new.files])
    keep_old = old is not None and RiskLevel(old["level"]).order > new.level.order
    return {
        "key": new.key,
        "level": old["level"] if old and keep_old else new.level.value,
        "text": old["text"] if old and keep_old else new.text,
        "files": list(files)[:_MAX_FILES],
    }


def _outgrown(chosen: dict[str, Any], reasons: list[dict[str, Any]]) -> bool:
    """Whether there is a reason for a higher level that the person didn't know about."""
    level, knew = RiskLevel(chosen["level"]), chosen["knew"]
    return any(
        RiskLevel(r["level"]).order > level.order
        and (r["key"] not in knew or bool(set(r["files"]) - set(knew[r["key"]])))
        for r in reasons
    )


def _store(pr: PullRequest, record: dict[str, Any]) -> None:
    levels = [RiskLevel(r["level"]) for r in record["reasons"]]
    if chosen := record.get("set"):
        pr.risk_level = chosen["level"]
    else:
        pr.risk_level = max(levels, key=lambda level: level.order).value if levels else None
    pr.risk = record


def _reason_text(reason: dict[str, Any]) -> str:
    files = reason["files"]
    if not files:
        return str(reason["text"])
    more = f" and {len(files) - 1} more" if len(files) > 1 else ""
    return f"{reason['text']} ({files[0]}{more})"
