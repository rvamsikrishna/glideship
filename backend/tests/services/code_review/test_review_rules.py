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

"""The pure rules of a review: reading diffs, merging, voting, picking, approving."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.models.pr_review_assignment import ReviewerSlot
from app.models.pr_review_finding import FindingSeverity
from app.models.pull_request import PRReviewStatus, PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.services.code_review.approval import approval_state, note_new_commits, record_approval
from app.services.code_review.assignment import Candidate, choose
from app.services.code_review.comments import MARKER, safe_text
from app.services.code_review.findings import (
    hold_back,
    merge_duplicates,
    parse_findings,
    without_known,
)
from app.services.code_review.insights import trend
from app.services.code_review.patch import chunk_files, diff_hash, parse_diff
from app.services.code_review.tracking import is_own_post
from app.services.code_review.types import Finding, ReviewWorkspace
from app.services.code_review.verify import Vote, settle

DIFF = """diff --git a/app/a.py b/app/a.py
index 1..2 100644
--- a/app/a.py
+++ b/app/a.py
@@ -10,6 +10,7 @@ def f():
 one
 two
 three
-old
+new
+diff --git a/fake b/fake
 four
 five
diff --git a/package-lock.json b/package-lock.json
--- a/package-lock.json
+++ b/package-lock.json
@@ -1 +1 @@
-1
+2
"""


def _finding(title: str = "Refund pays twice", line: int | None = 14, **over: object) -> Finding:
    base: dict[str, object] = {
        "file": "app/a.py",
        "line": line,
        "severity": FindingSeverity.IMPORTANT,
        "category": "correctness",
        "title": title,
        "body": "Body",
    }
    return Finding(**{**base, **over})  # type: ignore[arg-type]


# ── diffs ───────────────────────────────────────────────────────


def test_lines_are_numbered_as_in_the_new_file() -> None:
    code, lock = parse_diff(DIFF)
    assert "    13 + new" in code.text
    # A changed line that looks like a header doesn't start a new file.
    assert "    14 + diff --git a/fake b/fake" in code.text
    assert (code.added, code.removed) == (2, 1)
    assert code.commentable == {10, 11, 12, 13, 14, 15, 16}
    assert lock.skipped and not code.skipped


def test_the_hash_ignores_where_the_change_sits() -> None:
    moved = DIFF.replace("@@ -10,6 +10,7 @@", "@@ -90,6 +90,7 @@").replace(" three", " other")
    assert diff_hash(parse_diff(DIFF)) == diff_hash(parse_diff(moved))
    changed = DIFF.replace("+new", "+newer")
    assert diff_hash(parse_diff(DIFF)) != diff_hash(parse_diff(changed))


def test_no_file_is_dropped_when_a_big_diff_is_split() -> None:
    body = "\n".join(f"+line {i}" for i in range(700))
    diff = "\n".join(
        f"diff --git a/f{n}.py b/f{n}.py\n--- a/f{n}.py\n+++ b/f{n}.py\n@@ -0,0 +1,700 @@\n{body}"
        for n in range(12)
    )
    joined = "\n".join(chunk_files(parse_diff(diff)))
    assert all(f"=== f{n}.py" in joined for n in range(12))


# ── findings ────────────────────────────────────────────────────


def test_malformed_and_invented_reports_are_dropped(tmp_path: Path) -> None:
    files = parse_diff(DIFF)
    workspace = ReviewWorkspace(tmp_path, "h", "b", "d", files, (), ())
    raw = [
        {"file": "app/a.py", "line": "13-15", "title": "T", "body": "B", "severity": "important"},
        {"file": "app/ghost.py", "line": 1, "title": "T", "body": "B"},
        {"file": "../../etc/passwd", "line": 1, "title": "T", "body": "B"},
        {"file": "app/a.py", "title": "No body"},
        "nonsense",
    ]
    (kept,) = parse_findings({"findings": raw}, "security", workspace)
    assert (kept.file, kept.line, kept.category) == ("app/a.py", 13, "other")


def test_two_reviewers_on_one_problem_make_one_finding() -> None:
    a = _finding(lenses=("correctness",), severity=FindingSeverity.NIT)
    b = _finding("Refund pays the shopper twice", 15, lenses=("security",))
    far = _finding("Cancelled orders are charged", 90)
    merged = merge_duplicates([a, b, far])
    assert len(merged) == 2
    assert merged[0].severity is FindingSeverity.IMPORTANT
    assert set(merged[0].lenses) == {"correctness", "security"}
    assert without_known(merged, [a]) == [far]


def test_important_findings_are_never_held_back() -> None:
    important = [_finding(f"Problem {i}", i) for i in range(30)]
    nits = [_finding(f"Small {i}", i, severity=FindingSeverity.NIT) for i in range(9)]
    kept, held = hold_back(important + nits, max_nits=5, max_total=25)
    assert (len(kept), held) == (30, 9)


@pytest.mark.parametrize(
    ("verdicts", "stands"),
    [
        (["confirmed", "confirmed", "rejected"], True),
        (["confirmed", "rejected", "unsure"], False),
        (["confirmed", "rejected"], False),
        (["confirmed"], True),
    ],
)
def test_most_verifiers_have_to_confirm(verdicts: list[str], stands: bool) -> None:
    assert (settle(_finding(), [Vote(v) for v in verdicts]) is not None) is stands


def test_a_problem_the_pr_did_not_cause_is_marked_so() -> None:
    settled = settle(_finding(), [Vote("confirmed", None, False)] * 2)
    assert settled is not None and settled.severity is FindingSeverity.PRE_EXISTING


# ── what gets posted ────────────────────────────────────────────


def test_posted_text_leaks_no_secret_and_pings_nobody() -> None:
    token = "ghp_" + "a" * 30
    text = safe_text(f"Key {token} for @octo, see `@decorator` {MARKER}")
    assert token not in text and MARKER not in text
    assert "@octo" not in text and "`@decorator`" in text


def test_only_our_app_can_post_as_us() -> None:
    assert is_own_post("glideship[bot]", f"Hi {MARKER}")
    assert not is_own_post("mallory", f"Hi {MARKER}")
    assert not is_own_post("other[bot]", "Hi")


# ── picking a reviewer ──────────────────────────────────────────


def _pair(load: int, other: int, **primary: str) -> list[Candidate]:
    return [
        Candidate(uuid.uuid4(), ReviewerSlot.PRIMARY, "Rita", "rita", load, **primary),
        Candidate(uuid.uuid4(), ReviewerSlot.SECONDARY, "Sam", "sam", other),
    ]


@pytest.mark.parametrize(
    ("load", "other", "picked", "over"),
    [(2, 0, "Rita", False), (3, 2, "Sam", False), (5, 4, "Sam", True), (4, 4, "Rita", True)],
)
def test_the_secondary_steps_in_when_the_primary_is_busy(
    load: int, other: int, picked: str, over: bool
) -> None:
    choice = choose(_pair(load, other), busy_limit=3)
    assert choice is not None
    assert (choice.candidate.name, choice.over_limit) == (picked, over)


def test_an_unavailable_primary_is_passed_over_with_the_reason() -> None:
    choice = choose(_pair(0, 0, blocked="is on leave"), busy_limit=3)
    assert choice is not None
    assert (choice.candidate.name, choice.reason) == ("Sam", "Rita is on leave")


# ── approval ────────────────────────────────────────────────────


def _pr(**over: object) -> PullRequest:
    fields = {"state": PRState.OPEN, "approval_required": True, "head_sha": "a", **over}
    return PullRequest(**fields)


def test_an_approval_counts_for_the_approved_commit_only() -> None:
    repo = TrackedRepository(primary_reviewer_id=uuid.uuid4())
    pr = _pr()
    assert not approval_state(pr, repo).satisfied
    record_approval(pr, uuid.uuid4(), "a")
    assert approval_state(pr, repo).satisfied
    assert note_new_commits(pr, "b") and pr.review_status == PRReviewStatus.PENDING
    assert not approval_state(pr, repo).satisfied


def test_approval_is_not_asked_where_nobody_could_give_it() -> None:
    assert approval_state(_pr(), TrackedRepository()).satisfied
    older = _pr(approval_required=False, head_sha=None)
    assert approval_state(older, TrackedRepository(primary_reviewer_id=uuid.uuid4())).satisfied
    assert not approval_state(older, None).approved


# ── progress ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([4.0, 3.0, 2.0], "improving"),
        ([2.0, None, 4.0], "slipping"),
        ([2.0, 2.0, 2.1], "steady"),
        ([0.0, 0.0, 0.0], "steady"),
        ([4.0, 2.0, None], "not_enough_data"),
        ([None, None, 1.0], "not_enough_data"),
    ],
)
def test_trend(values: list[float | None], expected: str) -> None:
    assert trend(values) == expected


def test_recording_an_approval_keeps_the_time() -> None:
    pr = _pr()
    record_approval(pr, uuid.uuid4(), None)
    assert pr.approved_sha == "a"
    assert pr.approved_at is not None and pr.approved_at <= datetime.now(UTC)
