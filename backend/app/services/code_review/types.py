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

"""Values passed between the steps of an automated review."""

import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.models.pr_review_finding import FindingSeverity

CATEGORIES = (
    "correctness",
    "security",
    "data_loss",
    "concurrency",
    "error_handling",
    "integration",
    "performance",
    "requirements",
    "tests",
    "other",
)


class ReviewDepth(StrEnum):
    """How much work a review does."""

    QUICK = "quick"
    STANDARD = "standard"
    DEEP = "deep"


class ReviewError(Exception):
    """A review could not be completed; the message is shown to people."""


@dataclass(frozen=True)
class ReviewTarget:
    """The pull request under review and the clone it is checked out from."""

    pull_request_id: uuid.UUID
    bud_id: uuid.UUID
    repo_id: uuid.UUID
    repo_name: str
    repo_path: str
    full_name: str
    number: int
    title: str
    body: str
    head_branch: str
    base_branch: str


@dataclass(frozen=True)
class FileDiff:
    """One changed file, ready for reviewers to read."""

    path: str
    old_path: str | None
    text: str
    added: int
    removed: int
    # New-side line numbers GitHub accepts an inline comment on.
    commentable: frozenset[int]
    # Lockfiles, generated or binary files: listed, but not reviewed.
    skipped: bool = False

    @property
    def size(self) -> int:
        """Lines of annotated diff."""
        return self.text.count("\n") + 1


@dataclass(frozen=True)
class ReviewWorkspace:
    """A checkout of the PR head with the review material written beside it."""

    path: Path
    head_sha: str
    base_sha: str
    diff_hash: str
    files: tuple[FileDiff, ...]
    chunks: tuple[str, ...]
    guidance: tuple[str, ...]
    # The diff since the last reviewed commit, when there is one.
    incremental: str | None = None

    @property
    def reviewed_files(self) -> tuple[FileDiff, ...]:
        """The files reviewers are asked to look at."""
        return tuple(f for f in self.files if not f.skipped)

    @property
    def changed_lines(self) -> int:
        """Added plus removed lines in the reviewed files."""
        return sum(f.added + f.removed for f in self.reviewed_files)

    def file(self, path: str) -> FileDiff | None:
        """The changed file at ``path``, if the PR touches it."""
        return next((f for f in self.files if f.path == path), None)


@dataclass(frozen=True)
class Finding:
    """A problem a reviewer reported."""

    file: str
    line: int | None
    severity: FindingSeverity
    category: str
    title: str
    body: str
    evidence: str = ""
    # Which reviewers reported it; more than one is a good sign.
    lenses: tuple[str, ...] = ()
    # Share of verifiers that agreed, set once verified.
    agreement: float = 0.0


@dataclass(frozen=True)
class KnownFinding:
    """A finding from an earlier round, given to the next one."""

    id: uuid.UUID
    file: str
    line: int | None
    category: str
    title: str
    body: str
    status: str


@dataclass(frozen=True)
class RepoMemory:
    """What earlier reviews of this repository taught us."""

    missed: tuple[str, ...] = ()
    dismissed: tuple[str, ...] = ()
    common: tuple[str, ...] = ()


@dataclass
class ReviewStats:
    """What ran, what failed, and what it cost."""

    reviewers: list[str] = field(default_factory=list)
    failed_reviewers: list[str] = field(default_factory=list)
    verifiers: int = 0
    failed_verifiers: int = 0
    candidates: int = 0
    rejected: int = 0
    held_back_nits: int = 0
    cost_usd: float = 0.0

    @property
    def partial(self) -> bool:
        """Whether part of the review did not run."""
        return bool(self.failed_reviewers)


@dataclass(frozen=True)
class ReviewOutcome:
    """What a finished review wants to post."""

    findings: tuple[Finding, ...]
    # Earlier findings the new commits fixed.
    fixed: tuple[KnownFinding, ...]
    stats: ReviewStats
    round: int
    automation_test_plan: str = ""
    manual_test_plan: str = ""
    # The answer of the reviewer who judged the risk, read by ``risk.py``.
    risk: dict[str, Any] | None = None
