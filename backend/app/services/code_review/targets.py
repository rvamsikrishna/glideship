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

"""Which pull requests a BUD's review covers, and what they were meant to do."""

import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.bud import BUDDocument
from app.repositories.pull_request import PullRequestRepository
from app.repositories.tracked_repository import TrackedRepoRepository
from app.services.bud_agent_context import format_code_locations_section, load_bud_agent_context
from app.services.code_review.types import ReviewTarget

_SECTION_LIMIT = 40_000


async def load_targets(
    db: AsyncSession, org_id: uuid.UUID, bud: BUDDocument
) -> list[ReviewTarget]:
    """The BUD's open pull requests that have a clone on this machine to read."""
    prs = await PullRequestRepository(db, org_id=org_id).get_open_for_bud(bud.id)
    repos = {
        repo.id: repo
        for repo in await TrackedRepoRepository(db, org_id=org_id).list_in_org_by_ids(
            [pr.repo_id for pr in prs if pr.repo_id is not None]
        )
    }
    targets: list[ReviewTarget] = []
    for pr in sorted(prs, key=lambda p: p.created_at):
        repo = repos.get(pr.repo_id) if pr.repo_id else None
        if repo is None or not repo.path or not Path(repo.path).is_dir():
            continue
        targets.append(
            ReviewTarget(
                pull_request_id=pr.id,
                bud_id=bud.id,
                repo_id=repo.id,
                repo_name=repo.name,
                repo_path=repo.path,
                full_name=pr.github_repo_full_name,
                number=pr.github_pr_number,
                title=pr.title,
                body=pr.body or "",
                head_branch=pr.head_branch,
                base_branch=pr.base_branch,
            )
        )
    return targets


async def ticket_text(db: AsyncSession, org_id: uuid.UUID, bud: BUDDocument) -> str:
    """The BUD's requirements, technical plan and linked code, for reviewers to read."""
    parts = [f"# BUD-{bud.bud_number:03d}: {bud.title}"]
    for heading, text in (
        ("Requirements", bud.requirements_md),
        ("Technical plan", bud.tech_spec_md),
    ):
        if text and text.strip():
            parts.append(f"## {heading}\n\n{text.strip()[:_SECTION_LIMIT]}")
    context = await load_bud_agent_context(db, bud_id=bud.id, org_id=org_id)
    linked = format_code_locations_section(
        context.linked_features,
        heading="## Code of the features this belongs to",
        instruction=(
            "Where the linked features live today. Use it to see what the change could affect, "
            "and what it may have forgotten."
        ),
    )
    if linked:
        parts.append(linked)
    return "\n\n".join(parts)
