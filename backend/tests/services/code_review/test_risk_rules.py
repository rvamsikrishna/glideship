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

"""How risky a change is, who may lower it, and how many approvals that asks for."""

from __future__ import annotations

import uuid

import pytest

from app.models.pull_request import PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.services.code_review.approval import (
    approval_state,
    current_approvers,
    note_new_commits,
    record_approval,
)
from app.services.code_review.patch import parse_diff
from app.services.code_review.risk import note_risk, parse_ai_risk, risk_text, set_risk
from app.services.code_review.risk_rules import RiskLevel, RiskReason, assess

RITA = User(id=uuid.uuid4(), name="Rita", email="rita@example.invalid")


def _diff(path: str, *added: str) -> str:
    lines = added or ("x = 1",)
    body = "\n".join(f"+{line}" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n{body}\n"
    )


def _level(*diffs: str, extra: tuple[str, ...] = ()) -> RiskLevel:
    reasons = assess(parse_diff("".join(diffs)), extra)
    return max((r.level for r in reasons), key=lambda level: level.order)


def _pr(**over: object) -> PullRequest:
    fields = {"state": PRState.OPEN, "approval_required": True, "head_sha": "a", **over}
    return PullRequest(**fields)


@pytest.mark.parametrize(
    ("path", "level"),
    [
        ("README.md", RiskLevel.LOW),
        ("tests/test_refunds.py", RiskLevel.LOW),
        ("src/locales/de.json", RiskLevel.LOW),
        ("src/cart/Totals.vue", RiskLevel.MEDIUM),
        # Words inside other words don't count.
        ("src/authors/list.py", RiskLevel.MEDIUM),
        ("src/keyboard.ts", RiskLevel.MEDIUM),
        ("src/RefundService.ts", RiskLevel.HIGH),
        ("app/core/oauth_login.py", RiskLevel.HIGH),
        ("alembic/versions/1_x.py", RiskLevel.HIGH),
        ("config/.env.production", RiskLevel.HIGH),
        (".github/workflows/ci.yml", RiskLevel.HIGH),
        ("Dockerfile", RiskLevel.HIGH),
    ],
)
def test_the_files_set_the_level(path: str, level: RiskLevel) -> None:
    assert _level(_diff(path)) is level


def test_one_risky_file_among_harmless_ones_is_enough() -> None:
    assert _level(_diff("README.md"), _diff("src/billing.py")) is RiskLevel.HIGH


def test_deleting_stored_data_is_high_risk_and_removing_that_code_is_not() -> None:
    line = 'db.execute("DELETE FROM orders")'
    assert _level(_diff("src/cart.py", line)) is RiskLevel.HIGH
    removed = _diff("src/cart.py", line).replace("\n+db", "\n-db").replace("+1,1", "+0,0")
    assert _level(removed) is RiskLevel.MEDIUM


def test_a_teams_own_paths_count_even_for_docs() -> None:
    assert _level(_diff("docs/terms/uk.md"), extra=("docs/terms/",)) is RiskLevel.HIGH
    assert _level(_diff("docs/termsheet.md"), extra=("docs/terms",)) is RiskLevel.LOW
    assert _level(_diff("src/tax_uk.py"), extra=("src/tax_*",)) is RiskLevel.HIGH


def test_a_very_large_change_goes_up_one_level() -> None:
    big = [f"row {i}" for i in range(1000)]
    assert _level(_diff("README.md", *big)) is RiskLevel.MEDIUM
    assert _level(_diff("src/cart.py", *big)) is RiskLevel.HIGH


def test_the_ai_can_raise_the_level_but_not_lower_it() -> None:
    pr = _pr()
    note_risk(pr, assess(parse_diff(_diff("src/cart.py"))), "a")
    assert pr.risk_level == "medium"
    low = parse_ai_risk({"risk": {"level": "low", "reason": "Trust me"}})
    high = parse_ai_risk({"risk": {"level": "HIGH", "reason": "Every order is charged twice."}})
    assert low is not None and high is not None
    note_risk(pr, [low], "a")
    assert pr.risk_level == "medium"
    note_risk(pr, [high], "a")
    assert (pr.risk_level, risk_text(pr)) == ("high", "Every order is charged twice")
    # A later, calmer look doesn't take it back.
    note_risk(pr, [low], "b")
    assert pr.risk_level == "high"


@pytest.mark.parametrize("answer", [None, {}, {"risk": "high"}, {"risk": {"level": "huge"}}])
def test_an_unusable_ai_level_is_ignored(answer: dict[str, object] | None) -> None:
    assert parse_ai_risk(answer) is None


def test_a_persons_level_holds_until_something_new_is_risky() -> None:
    pr = _pr()
    billing = RiskReason("money", RiskLevel.HIGH, "Money", ("src/billing.py",))
    note_risk(pr, [billing], "a")
    set_risk(pr, RiskLevel.LOW, RITA, "Only a comment changes")
    assert (pr.risk_level, risk_text(pr)) == ("low", "Set by Rita: Only a comment changes")

    note_risk(pr, [billing], "b")
    assert pr.risk_level == "low"
    note_risk(pr, [RiskReason("money", RiskLevel.HIGH, "Money", ("src/payout.py",))], "c")
    assert pr.risk_level == "high"


# ── two approvals ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("second", "level", "needed"),
    [
        (False, "high", 1),
        (True, "high", 2),
        (True, "medium", 1),
        (True, "low", 1),
        # Nobody could judge it, so it isn't waved through.
        (True, None, 2),
    ],
)
def test_only_high_risk_needs_two_and_only_where_switched_on(
    second: bool, level: str | None, needed: int
) -> None:
    repo = TrackedRepository(primary_reviewer_id=uuid.uuid4(), second_approval=second)
    assert approval_state(_pr(risk_level=level), repo).needed == needed


def test_two_approvals_have_to_come_from_two_people() -> None:
    repo = TrackedRepository(primary_reviewer_id=uuid.uuid4(), second_approval=True)
    pr, rita, sam = _pr(risk_level="high"), uuid.uuid4(), uuid.uuid4()
    record_approval(pr, rita, "a")
    record_approval(pr, rita, "a")
    assert not approval_state(pr, repo).satisfied
    record_approval(pr, sam, "a")
    assert approval_state(pr, repo).satisfied

    note_new_commits(pr, "b")
    assert current_approvers(pr) == []
    # Either of them again fills only one of the two places.
    record_approval(pr, sam, "b")
    record_approval(pr, sam, "b")
    assert current_approvers(pr) == [sam]
    record_approval(pr, rita, "b")
    assert set(current_approvers(pr)) == {rita, sam}
