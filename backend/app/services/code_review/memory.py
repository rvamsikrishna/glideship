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

"""What earlier reviews of a repository taught us, for the next one."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pr_review_miss import PRReviewMissRepository
from app.services.code_review.types import RepoMemory

_LOOK_BACK = timedelta(days=90)
_MAX_ITEMS = 10
_COMMON_AT_LEAST = 3


async def load_memory(db: AsyncSession, org_id: uuid.UUID, repo_id: uuid.UUID) -> RepoMemory:
    """Confirmed misses, dismissed findings and recurring problems of the last 90 days."""
    since = datetime.now(UTC) - _LOOK_BACK
    findings = PRReviewFindingRepository(db, org_id=org_id)
    misses = await PRReviewMissRepository(db, org_id=org_id).confirmed_for_repo(
        repo_id, since, _MAX_ITEMS
    )
    dismissed = await findings.dismissed_titles(repo_id, since, _MAX_ITEMS)
    common = await findings.common_categories(
        repo_id, since, at_least=_COMMON_AT_LEAST, limit=_MAX_ITEMS // 2
    )
    return RepoMemory(
        missed=tuple(f"{category}: {_line(text)}" for category, text in misses),
        dismissed=tuple(f"{category}: {_line(title)}" for category, title in dismissed),
        common=tuple(f"{category} ({count} times)" for category, count in common),
    )


def _line(text: str) -> str:
    return " ".join(text.split())[:240]
