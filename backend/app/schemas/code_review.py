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

"""Settings and responses for reviewers, review progress and missed bugs."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.services.code_review.types import ReviewDepth


class CodeReviewSettings(BaseModel):
    """Org-level code review settings, stored under ``org.config["code_review"]``."""

    # Open pull requests plus BUDs in development at which a reviewer counts
    # as busy, so the repository's secondary reviewer is asked instead.
    busy_limit: int = Field(default=3, ge=1, le=20, alias="busyLimit")
    depth: ReviewDepth = ReviewDepth.DEEP

    model_config = {"populate_by_name": True}


class RepoReviewersUpdate(BaseModel):
    """Who reviews a repository. ``None`` clears a slot."""

    primary_reviewer_id: uuid.UUID | None = Field(default=None, alias="primaryReviewerId")
    secondary_reviewer_id: uuid.UUID | None = Field(default=None, alias="secondaryReviewerId")

    model_config = {"populate_by_name": True}


class ReviewerOption(BaseModel):
    """Someone who can be picked as a reviewer."""

    id: uuid.UUID
    name: str
    has_github: bool = Field(alias="hasGithub")

    model_config = {"populate_by_name": True}


class ReviewCounts(BaseModel):
    """Findings on a pull request, by who raised them and what became of them."""

    ai: int = 0
    human: int = 0
    important: int = 0
    fixed: int = 0
    dismissed: int = 0
    open: int = 0


class PullRequestReviewRead(BaseModel):
    """How the review of one pull request went."""

    pr_number: int
    pr_url: str
    pr_title: str
    repo_name: str
    pr_state: str
    author_name: str
    opened_at: datetime
    ai_rounds: int
    ai_status: str | None = None
    ai_finished_at: datetime | None = None
    reviewer_name: str | None = None
    reviewer_slot: str | None = None
    assignment_reason: str | None = None
    requested_at: datetime | None = None
    first_response_at: datetime | None = None
    approved_at: datetime | None = None
    merged_at: datetime | None = None
    findings: ReviewCounts


class BudReviewActivityRead(BaseModel):
    """Review history of every pull request on a BUD."""

    pull_requests: list[PullRequestReviewRead]


class CategoryCount(BaseModel):
    """How often one kind of problem came up."""

    category: str
    count: int


class TeamReviewOverviewRead(BaseModel):
    """Review numbers for the whole team, with nobody singled out."""

    days: int
    pull_requests: int
    ai_reviews: int
    ai_findings: int
    human_findings: int
    # Share of settled AI findings the authors fixed rather than turned down.
    ai_fixed_pct: float | None = None
    median_first_response_hours: float | None = None
    median_approval_hours: float | None = None
    missed_bugs: int
    top_categories: list[CategoryCount]


class PeriodRead(BaseModel):
    """One person's numbers over a stretch of time."""

    label: str
    pull_requests: int
    important_per_pr: float | None = None
    first_try_pct: float | None = None
    reviews: int
    median_first_response_hours: float | None = None
    problems_caught: int
    bugs_missed: int


Trend = Literal["improving", "steady", "slipping", "not_enough_data"]


class PersonReviewProgressRead(BaseModel):
    """One person's progress as an author and as a reviewer."""

    user_id: uuid.UUID
    name: str
    periods: list[PeriodRead]
    authoring_trend: Trend
    reviewing_trend: Trend
    # What reviewers keep finding in this person's pull requests.
    recurring: list[CategoryCount]
    focus: str | None = None


class PersonOption(BaseModel):
    """Someone whose progress the viewer may open."""

    user_id: uuid.UUID
    name: str
    is_self: bool


class MissRead(BaseModel):
    """A bug that a review may have let through."""

    id: uuid.UUID
    bug_id: uuid.UUID
    bug_number: int
    bug_title: str
    pr_number: int
    pr_url: str
    repo_name: str
    category: str
    explanation: str
    status: str
    created_at: datetime


class MissDecision(BaseModel):
    """Whether the review really should have caught the bug."""

    confirmed: bool
