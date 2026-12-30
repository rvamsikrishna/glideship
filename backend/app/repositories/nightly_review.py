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

"""Data access for the nightly review: its runs, and the problems it found."""

import uuid
from collections.abc import Collection
from datetime import UTC, date, datetime

from sqlalchemy import Row, func, select
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.nightly_review import (
    NightlyProblem,
    NightlyReviewRun,
    NightlyRunStatus,
    ProblemStatus,
)
from app.models.tracked_repository import TrackedRepository
from app.repositories.base import BaseRepository


class NightlyRunRepository(BaseRepository[NightlyReviewRun]):
    """Nightly runs in one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        super().__init__(NightlyReviewRun, db, org_id=org_id)
        self._org = org_id

    async def places_taken(self, night: date) -> set[int]:
        """Which of the night's parts some scheduler already started."""
        stmt = self._scoped(select(NightlyReviewRun.place).where(NightlyReviewRun.night == night))
        return set((await self._db.scalars(stmt)).all())

    async def claim(self, repo_id: uuid.UUID, night: date, place: int) -> uuid.UUID | None:
        """Take one part of the night; ``None`` when another scheduler already has."""
        inserted = await self._db.execute(
            insert(NightlyReviewRun)
            .values(
                id=uuid.uuid4(),
                org_id=self._org,
                repo_id=repo_id,
                night=night,
                place=place,
                status=NightlyRunStatus.RUNNING.value,
            )
            .on_conflict_do_nothing(constraint="uq_nightly_review_run_place")
            .returning(NightlyReviewRun.id)
        )
        return inserted.scalar_one_or_none()

    async def last_started(self) -> dict[uuid.UUID, datetime]:
        """When each repository last had a turn."""
        stmt = self._scoped(
            select(NightlyReviewRun.repo_id, func.max(NightlyReviewRun.created_at)).group_by(
                NightlyReviewRun.repo_id
            )
        )
        return {row[0]: row[1] for row in (await self._db.execute(stmt)).all()}

    async def last_read(self, repo_id: uuid.UUID) -> dict[str, date]:
        """The night each file of a repository was last read."""
        path = func.jsonb_array_elements_text(NightlyReviewRun.files).label("path")
        reads = self._scoped(
            select(path, NightlyReviewRun.night).where(
                NightlyReviewRun.repo_id == repo_id,
                NightlyReviewRun.status == NightlyRunStatus.COMPLETED.value,
            )
        ).subquery()
        stmt = select(reads.c.path, func.max(reads.c.night)).group_by(reads.c.path)
        return {row[0]: row[1] for row in (await self._db.execute(stmt)).all()}

    async def fail_stuck(self, before: datetime) -> None:
        """Fail runs a restart left running."""
        await self._db.execute(
            sql_update(NightlyReviewRun)
            .where(
                NightlyReviewRun.org_id == self._org,
                NightlyReviewRun.status == NightlyRunStatus.RUNNING.value,
                NightlyReviewRun.created_at < before,
            )
            .values(
                status=NightlyRunStatus.FAILED.value,
                error="It was stopped before it finished",
                finished_at=datetime.now(UTC),
            )
        )

    async def take_unannounced(self) -> list[uuid.UUID]:
        """Finished runs nobody was told about, now marked as told."""
        taken = await self._db.execute(
            sql_update(NightlyReviewRun)
            .where(
                NightlyReviewRun.org_id == self._org,
                NightlyReviewRun.status == NightlyRunStatus.COMPLETED.value,
                NightlyReviewRun.announced_at.is_(None),
            )
            .values(announced_at=datetime.now(UTC))
            .returning(NightlyReviewRun.id)
        )
        return list(taken.scalars().all())

    async def recent(self, limit: int) -> list[Row[tuple[NightlyReviewRun, str]]]:
        """The latest runs with their repository's name, newest first."""
        stmt = (
            select(NightlyReviewRun, TrackedRepository.name)
            .join(TrackedRepository, TrackedRepository.id == NightlyReviewRun.repo_id)
            .where(NightlyReviewRun.org_id == self._org)
            .order_by(NightlyReviewRun.created_at.desc())
            .limit(limit)
        )
        return list((await self._db.execute(stmt)).all())


class NightlyProblemRepository(BaseRepository[NightlyProblem]):
    """Problems the nightly review found in one org."""

    def __init__(self, db: AsyncSession, *, org_id: uuid.UUID) -> None:
        """Initialize the repository."""
        super().__init__(NightlyProblem, db, org_id=org_id)
        self._org = org_id

    async def for_repo(self, repo_id: uuid.UUID) -> list[NightlyProblem]:
        """Everything ever found in a repository, newest first."""
        stmt = self._scoped(
            select(NightlyProblem)
            .where(NightlyProblem.repo_id == repo_id)
            .order_by(NightlyProblem.created_at.desc())
        )
        return list((await self._db.scalars(stmt)).all())

    async def undecided(
        self, *, run_ids: Collection[uuid.UUID] | None = None, limit: int = 200
    ) -> list[Row[tuple[NightlyProblem, TrackedRepository, str | None]]]:
        """Open problems, oldest first, with their repository and the commit read."""
        stmt = (
            select(NightlyProblem, TrackedRepository, NightlyReviewRun.head_sha)
            .join(TrackedRepository, TrackedRepository.id == NightlyProblem.repo_id)
            .outerjoin(NightlyReviewRun, NightlyReviewRun.id == NightlyProblem.run_id)
            .where(
                NightlyProblem.org_id == self._org,
                NightlyProblem.status == ProblemStatus.OPEN.value,
            )
            .order_by(NightlyProblem.created_at, NightlyProblem.id)
            .limit(limit)
        )
        if run_ids is not None:
            stmt = stmt.where(NightlyProblem.run_id.in_(list(run_ids)))
        return list((await self._db.execute(stmt)).all())

    async def lock(self, problem_id: uuid.UUID) -> NightlyProblem | None:
        """The problem, held so two people can't decide on it at once."""
        stmt = self._scoped(
            select(NightlyProblem).where(NightlyProblem.id == problem_id).with_for_update()
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()
