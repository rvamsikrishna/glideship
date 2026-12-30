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

"""Review numbers: for the team as a whole, and for one person.

A person's numbers are for them and their manager. The team view never names
anyone.
"""

import statistics
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pr_review_finding import FindingSource, FindingStatus
from app.repositories.employee_reporting_manager import EmployeeReportingManagerRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.pr_review_insights import (
    AnsweredReview,
    AuthoredPR,
    PRReviewInsightsRepository,
)
from app.repositories.pr_review_run import PRReviewRunRepository
from app.schemas.code_review import (
    CategoryCount,
    PeriodRead,
    PersonOption,
    PersonReviewProgressRead,
    TeamReviewOverviewRead,
    Trend,
)

_PERIOD = timedelta(days=30)
_LABELS = ("60 to 90 days ago", "30 to 60 days ago", "Last 30 days")
# Fewer than this many in a period says nothing about a person.
_ENOUGH = 3
# A change smaller than this is noise.
_NOTICEABLE = 0.15


async def team_overview(db: AsyncSession, org_id: uuid.UUID, days: int) -> TeamReviewOverviewRead:
    """How reviews went for everyone together."""
    since = datetime.now(UTC) - timedelta(days=days)
    repo = PRReviewInsightsRepository(db, org_id=org_id)
    counts = await repo.finding_counts(since)
    ai, human = FindingSource.AI.value, FindingSource.HUMAN.value
    fixed = counts.get((ai, FindingStatus.FIXED.value), 0)
    dismissed = counts.get((ai, FindingStatus.DISMISSED.value), 0)
    return TeamReviewOverviewRead(
        days=days,
        pull_requests=await repo.pull_requests_read(since),
        ai_reviews=await PRReviewRunRepository(db, org_id=org_id).count_completed_since(since),
        ai_findings=sum(n for (source, _), n in counts.items() if source == ai),
        human_findings=sum(n for (source, _), n in counts.items() if source == human),
        ai_fixed_pct=_percent(fixed, fixed + dismissed),
        median_first_response_hours=_response_hours(await repo.answered(since)),
        median_approval_hours=_median_hours(await repo.approval_waits(since)),
        missed_bugs=len(await repo.missed(since)),
        top_categories=[
            CategoryCount(category=c, count=n) for c, n in await repo.categories(since, 5)
        ],
    )


async def people_visible_to(
    db: AsyncSession, org_id: uuid.UUID, viewer_id: uuid.UUID
) -> list[PersonOption]:
    """The viewer, then the people who report to them."""
    edges = await EmployeeReportingManagerRepository(db, org_id=org_id).reporting_edges()
    reports = {employee for employee, manager in edges if manager == viewer_id} - {viewer_id}
    members = await PRReviewAssignmentRepository(db, org_id=org_id).active_members(
        reports | {viewer_id}
    )
    people = [
        PersonOption(user_id=user.id, name=user.name, is_self=user.id == viewer_id)
        for user in members.values()
    ]
    return sorted(people, key=lambda p: (not p.is_self, p.name.lower()))


async def person_progress(
    db: AsyncSession, org_id: uuid.UUID, person: PersonOption
) -> PersonReviewProgressRead:
    """One person's last three 30-day periods, oldest first. Check who's asking first."""
    now = datetime.now(UTC)
    since = now - _PERIOD * len(_LABELS)
    repo = PRReviewInsightsRepository(db, org_id=org_id)
    authored = await repo.authored(person.user_id, since)
    answered = await repo.answered(since, reviewer_id=person.user_id)
    caught = await repo.caught_by(person.user_id, since)
    missed = await repo.missed(since, approver_id=person.user_id)
    periods = []
    for index, label in enumerate(_LABELS):
        start = since + _PERIOD * index
        end = start + _PERIOD if index < len(_LABELS) - 1 else datetime.max.replace(tzinfo=UTC)
        periods.append(
            _period(
                label,
                [pr for pr in authored if start <= pr.created_at < end],
                [review for review in answered if start <= review.first_response_at < end],
                caught=sum(start <= at < end for at in caught),
                missed=sum(start <= at < end for at in missed),
            )
        )
    recurring = [
        CategoryCount(category=category, count=count)
        for category, count in await repo.categories(since, 3, author_id=person.user_id)
        if count > 1
    ]
    return PersonReviewProgressRead(
        user_id=person.user_id,
        name=person.name,
        periods=periods,
        authoring_trend=trend(
            [p.important_per_pr if p.pull_requests >= _ENOUGH else None for p in periods]
        ),
        reviewing_trend=trend(
            [p.median_first_response_hours if p.reviews >= _ENOUGH else None for p in periods]
        ),
        recurring=recurring,
        focus=_focus(recurring),
    )


def _period(
    label: str,
    authored: Sequence[AuthoredPR],
    answered: Sequence[AnsweredReview],
    *,
    caught: int,
    missed: int,
) -> PeriodRead:
    approved = [pr for pr in authored if pr.approved]
    return PeriodRead(
        label=label,
        pull_requests=len(authored),
        important_per_pr=(
            round(sum(pr.important for pr in authored) / len(authored), 1) if authored else None
        ),
        first_try_pct=_percent(sum(pr.rounds <= 1 for pr in approved), len(approved)),
        reviews=len(answered),
        median_first_response_hours=_response_hours(answered),
        problems_caught=caught,
        bugs_missed=missed,
    )


def trend(values: Sequence[float | None]) -> Trend:
    """How a lower-is-better number moved from its first known value to its last.

    ``None`` marks a period with too little to go on. The latest period has to
    be known, or an old change would read as today's.
    """
    known = [value for value in values if value is not None]
    if len(known) < 2 or values[-1] is None:
        return "not_enough_data"
    before, now = known[0], known[-1]
    if abs(now - before) <= max(before, now) * _NOTICEABLE:
        return "steady"
    return "improving" if now < before else "slipping"


def _focus(recurring: Sequence[CategoryCount]) -> str | None:
    if not recurring:
        return None
    kind = recurring[0].category.replace("_", " ")
    return (
        f"Reviews most often find {kind} problems in this work "
        f"({recurring[0].count} in 90 days). Check for them before opening a pull request."
    )


def _percent(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _response_hours(reviews: Iterable[AnsweredReview]) -> float | None:
    return _median_hours([(r.requested_at, r.first_response_at) for r in reviews])


def _median_hours(spans: Iterable[tuple[datetime, datetime]]) -> float | None:
    hours = [max((end - start).total_seconds(), 0) / 3600 for start, end in spans]
    return round(statistics.median(hours), 1) if hours else None
