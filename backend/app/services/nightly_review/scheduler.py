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

"""Runs the nightly review, and sends what it found in the morning.

Two loops, because a review takes many minutes and the morning message of one
org must not wait for another's review. Claims in ``nightly_review_runs`` make
each part of a night happen once, however many ticks or backends there are.
"""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta, tzinfo

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.organization import Organization
from app.repositories.leave_policy import LeavePolicyRepository
from app.repositories.nightly_review import NightlyRunRepository
from app.repositories.organization import OrganizationRepository
from app.schemas.code_review import NightlyReviewSettings
from app.services.leave.digest_settings import org_zone
from app.services.nightly_review.announce import announce
from app.services.nightly_review.runner import ai_can_run, next_repo, read_one_part
from app.services.org_settings import get_code_review_settings
from app.services.scheduling.tick_loop import due_local_date, run_tick_loop

logger = structlog.get_logger(__name__)


async def review_tick(now_utc: datetime | None = None) -> None:
    """Start tonight's review for every org whose time has come, one org after another."""
    now = now_utc or datetime.now(UTC)
    window = timedelta(hours=settings.nightly_review.window_hours)
    for org_id, nightly, zone in await _enabled():
        night = due_local_date(now, zone, nightly.start_time, window=window)
        if night is None:
            continue
        try:
            await _review_org(org_id, nightly, night)
        except Exception:
            logger.exception("nightly_review_org_failed", org_id=str(org_id))


async def announce_tick(now_utc: datetime | None = None) -> None:
    """Send the morning message for every org whose time has come."""
    now = now_utc or datetime.now(UTC)
    window = timedelta(hours=settings.nightly_review.window_hours)
    for org_id, nightly, zone in await _enabled():
        if due_local_date(now, zone, nightly.notify_time, window=window) is None:
            continue
        try:
            await announce(org_id, nightly)
        except Exception:
            logger.exception("nightly_review_announce_failed", org_id=str(org_id))


async def _enabled() -> list[tuple[uuid.UUID, NightlyReviewSettings, tzinfo]]:
    """Every org with the nightly review on, and the clock it goes by."""
    found: list[tuple[uuid.UUID, NightlyReviewSettings, tzinfo]] = []
    async with AsyncSessionLocal() as db:
        for org_id, config in await OrganizationRepository(db).list_with_config_section(
            "code_review"
        ):
            nightly = get_code_review_settings(config).nightly
            if nightly.enabled:
                policy = await LeavePolicyRepository(db, org_id=org_id).get_default()
                zone = org_zone(config, policy.timezone if policy else None, org_id)
                found.append((org_id, nightly, zone))
    return found


async def _review_org(org_id: uuid.UUID, nightly: NightlyReviewSettings, night: date) -> None:
    for place in range(1, nightly.parts + 1):
        async with AsyncSessionLocal() as db:
            run_id = await _claim(db, org_id, nightly, night, place)
            await db.commit()
        if run_id is not None:
            await read_one_part(org_id, run_id)


async def _claim(
    db: AsyncSession, org_id: uuid.UUID, nightly: NightlyReviewSettings, night: date, place: int
) -> uuid.UUID | None:
    runs = NightlyRunRepository(db, org_id=org_id)
    await runs.fail_stuck(
        datetime.now(UTC) - timedelta(hours=settings.nightly_review.stuck_after_hours)
    )
    if place in await runs.places_taken(night):
        return None
    org = await db.get(Organization, org_id)
    if org is None or not await ai_can_run(db, org):
        return None
    repo = await next_repo(db, org_id, nightly)
    return await runs.claim(repo.id, night, place) if repo else None


async def run_forever() -> None:
    """Tick both loops until cancelled."""
    seconds = settings.nightly_review.tick_seconds
    async with asyncio.TaskGroup() as group:
        group.create_task(run_tick_loop("nightly_review", seconds, review_tick))
        group.create_task(run_tick_loop("nightly_review_announce", seconds, announce_tick))
