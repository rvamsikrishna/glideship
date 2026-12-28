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

"""Data access for automated review runs."""

import uuid
from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_run import PRReviewRun, ReviewRunStatus
from app.repositories.base import BaseRepository


class PRReviewRunRepository(BaseRepository[PRReviewRun]):
    """Automated review runs in one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        super().__init__(PRReviewRun, db, org_id=org_id)
        self._org = org_id

    async def last_completed(self, pull_request_id: uuid.UUID) -> PRReviewRun | None:
        """The newest review of the PR that finished and still counts."""
        stmt = self._scoped(
            select(PRReviewRun)
            .where(
                PRReviewRun.pull_request_id == pull_request_id,
                PRReviewRun.status == ReviewRunStatus.COMPLETED.value,
            )
            .order_by(PRReviewRun.created_at.desc())
            .limit(1)
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def latest_by_pr(
        self, pull_request_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, PRReviewRun]:
        """The newest run of each PR, whatever its status."""
        if not pull_request_ids:
            return {}
        stmt = self._scoped(
            select(PRReviewRun)
            .distinct(PRReviewRun.pull_request_id)
            .where(PRReviewRun.pull_request_id.in_(list(pull_request_ids)))
            .order_by(PRReviewRun.pull_request_id, PRReviewRun.created_at.desc())
        )
        return {run.pull_request_id: run for run in (await self._db.scalars(stmt)).all()}

    async def list_for_bud(self, bud_id: uuid.UUID) -> list[PRReviewRun]:
        """Every run on the BUD's PRs, oldest first."""
        stmt = self._scoped(
            select(PRReviewRun)
            .where(PRReviewRun.bud_id == bud_id)
            .order_by(PRReviewRun.created_at)
        )
        return list((await self._db.scalars(stmt)).all())

    async def close_unfinished(self, bud_id: uuid.UUID, error: str) -> None:
        """Fail runs a restart or crash left running."""
        await self._db.execute(
            sql_update(PRReviewRun)
            .where(
                PRReviewRun.org_id == self._org,
                PRReviewRun.bud_id == bud_id,
                PRReviewRun.status == ReviewRunStatus.RUNNING.value,
            )
            .values(
                status=ReviewRunStatus.FAILED.value, error=error, finished_at=datetime.now(UTC)
            )
        )

    async def supersede_for_bud(self, bud_id: uuid.UUID) -> None:
        """Set earlier reviews aside, so the next one looks at everything again."""
        await self._db.execute(
            sql_update(PRReviewRun)
            .where(
                PRReviewRun.org_id == self._org,
                PRReviewRun.bud_id == bud_id,
                PRReviewRun.status == ReviewRunStatus.COMPLETED.value,
            )
            .values(status=ReviewRunStatus.SUPERSEDED.value)
        )

    async def count_completed_since(self, since: datetime) -> int:
        """Finished automated reviews since ``since``."""
        done = (ReviewRunStatus.COMPLETED.value, ReviewRunStatus.SUPERSEDED.value)
        stmt = select(func.count(PRReviewRun.id)).where(
            PRReviewRun.org_id == self._org,
            PRReviewRun.created_at >= since,
            PRReviewRun.status.in_(done),
        )
        return int((await self._db.execute(stmt)).scalar_one())
