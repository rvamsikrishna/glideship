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

"""The code review endpoints: reviewers, settings, who sees whose progress, and misses."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.bud import BUDDocument, BUDStatus
from app.models.bug import Bug, BugStatus
from app.models.employee_profile import EmployeeProfile
from app.models.employee_reporting_manager import EmployeeReportingManager
from app.models.pr_review_assignment import PRReviewAssignment
from app.models.pr_review_finding import PRReviewFinding
from app.models.pr_review_miss import MissStatus, PRReviewMiss
from app.models.pr_review_run import PRReviewRun
from app.models.pull_request import PRState, PullRequest
from app.models.tracked_repository import TrackedRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.services.claude_runner import ClaudeRunResult
from app.services.code_review import misses
from app.services.code_review.memory import load_memory
from tests.fakes.seed import SeededOrg, auth_headers, seed_member, seed_org

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
BASE = "/api/v1/code-reviews"
NIGHTLY = {
    "enabled": False,
    "startTime": "02:00",
    "notifyTime": "09:00",
    "recipientIds": [],
    "repoIds": [],
    "parts": 1,
}


async def _repo(factory: Factory, org_id: uuid.UUID) -> uuid.UUID:
    async with factory() as db:
        tag = uuid.uuid4().hex[:6]
        row = TrackedRepository(
            org_id=org_id, path=f"/r/{tag}", name=tag, github_repo_full_name=f"acme/{tag}"
        )
        db.add(row)
        await db.commit()
        return row.id


async def _pull_request(
    factory: Factory, org_id: uuid.UUID, repo_id: uuid.UUID, author: uuid.UUID, **columns: object
) -> uuid.UUID:
    async with factory() as db:
        number = int(uuid.uuid4().int % 1_000_000)
        bud = BUDDocument(
            org_id=org_id, bud_number=number, title="Refunds", status=BUDStatus.CODE_REVIEW
        )
        db.add(bud)
        await db.flush()
        pr = PullRequest(
            **{
                "org_id": org_id,
                "bud_id": bud.id,
                "repo_id": repo_id,
                "github_pr_number": number,
                "github_pr_id": number,
                "github_repo_full_name": "acme/shop",
                "title": "Refund orders",
                "html_url": f"https://github.com/acme/shop/pull/{number}",
                "head_branch": "bud-1/x",
                "base_branch": "main",
                "state": PRState.OPEN,
                "author_github_login": "octo-dev",
                "author_user_id": author,
                "head_sha": "a" * 40,
                **columns,
            }
        )
        db.add(pr)
        await db.commit()
        return pr.id


async def _seed_history(
    factory: Factory, org_id: uuid.UUID, repo_id: uuid.UUID, author: uuid.UUID, reviewer: uuid.UUID
) -> uuid.UUID:
    """One reviewed PR with an AI and a human finding, answered after two hours."""
    pr_id = await _pull_request(factory, org_id, repo_id, author)
    asked = datetime.now(UTC) - timedelta(hours=5)
    async with factory() as db:
        db.add(
            PRReviewRun(
                org_id=org_id, pull_request_id=pr_id, status="completed", round=1,
                head_sha="a" * 40, base_sha="b" * 40, diff_hash="c" * 64,
            )
        )  # fmt: skip
        db.add(
            PRReviewAssignment(
                org_id=org_id, pull_request_id=pr_id, reviewer_id=reviewer, slot="primary",
                load=0, over_limit=False, reason="primary reviewer", rounds=1, requested_at=asked,
                first_response_at=asked + timedelta(hours=2),
            )
        )  # fmt: skip
        for source, who in (("ai", None), ("human", reviewer)):
            db.add(
                PRReviewFinding(
                    org_id=org_id, pull_request_id=pr_id, source=source, reviewer_user_id=who,
                    fingerprint=uuid.uuid4().hex, file="a.py", line=1, severity="important",
                    category="security", title="Leak", body="Leaks", status="fixed",
                )
            )  # fmt: skip
        await db.commit()
    return pr_id


async def _report_to(
    factory: Factory, org_id: uuid.UUID, employee: uuid.UUID, manager: uuid.UUID
) -> None:
    async with factory() as db:
        profile = EmployeeProfile(org_id=org_id, user_id=employee)
        db.add(profile)
        await db.flush()
        db.add(
            EmployeeReportingManager(org_id=org_id, profile_id=profile.id, manager_user_id=manager)
        )
        await db.commit()


@pytest.fixture
async def org(pg_session_factory: Factory) -> SeededOrg:
    """An org with an owner."""
    return await seed_org(pg_session_factory)


async def test_progress_is_for_the_person_and_their_manager(
    client: AsyncClient, pg_session_factory: Factory, org: SeededOrg
) -> None:
    dev, manager, peer = [
        await seed_member(pg_session_factory, org.org_id, name) for name in ("dev", "boss", "peer")
    ]
    await _report_to(pg_session_factory, org.org_id, dev, manager)
    repo = await _repo(pg_session_factory, org.org_id)
    await _seed_history(pg_session_factory, org.org_id, repo, dev, peer)

    async def read(viewer: uuid.UUID) -> int:
        url = f"{BASE}/people/{dev}"
        return (await client.get(url, headers=auth_headers(viewer, org.org_id))).status_code

    assert [await read(v) for v in (dev, manager)] == [200, 200]
    # Not a colleague, and not even the org's owner.
    assert [await read(v) for v in (peer, org.owner_id)] == [403, 403]

    people = await client.get(f"{BASE}/people", headers=auth_headers(manager, org.org_id))
    assert [(p["user_id"], p["is_self"]) for p in people.json()] == [
        (str(manager), True),
        (str(dev), False),
    ]
    body = (await client.get(f"{BASE}/people/{dev}", headers=auth_headers(dev, org.org_id))).json()
    latest = body["periods"][-1]
    assert (latest["pull_requests"], latest["important_per_pr"]) == (1, 2.0)
    assert body["authoring_trend"] == "not_enough_data"
    assert body["recurring"] == [{"category": "security", "count": 2}]
    reviewer = (
        await client.get(f"{BASE}/people/{peer}", headers=auth_headers(peer, org.org_id))
    ).json()["periods"][-1]
    assert (reviewer["reviews"], reviewer["median_first_response_hours"]) == (1, 2.0)
    assert reviewer["problems_caught"] == 1


async def test_the_team_overview_names_nobody(
    client: AsyncClient, pg_session_factory: Factory, org: SeededOrg
) -> None:
    dev = await seed_member(pg_session_factory, org.org_id, "dev")
    peer = await seed_member(pg_session_factory, org.org_id, "peer")
    repo = await _repo(pg_session_factory, org.org_id)
    await _seed_history(pg_session_factory, org.org_id, repo, dev, peer)

    resp = await client.get(f"{BASE}/overview", headers=auth_headers(peer, org.org_id))

    body = resp.json()
    assert (body["pull_requests"], body["ai_findings"], body["human_findings"]) == (1, 1, 1)
    assert (body["ai_fixed_pct"], body["median_first_response_hours"]) == (100.0, 2.0)
    assert str(dev) not in resp.text and str(peer) not in resp.text


async def test_reviewers_are_validated_and_shown_on_the_repo(
    client: AsyncClient, pg_session_factory: Factory, org: SeededOrg
) -> None:
    dev = await seed_member(pg_session_factory, org.org_id, "dev")
    other = await seed_org(pg_session_factory)
    repo = await _repo(pg_session_factory, org.org_id)
    owner = auth_headers(org.owner_id, org.org_id)
    url = f"{BASE}/repos/{repo}/reviewers"

    async def put(primary: object, secondary: object, headers: dict[str, str] = owner) -> int:
        body = {
            "primaryReviewerId": str(primary) if primary else None,
            "secondaryReviewerId": str(secondary) if secondary else None,
        }
        return (await client.put(url, json=body, headers=headers)).status_code

    assert await put(dev, dev) == 400
    assert await put(None, dev) == 400
    assert await put(dev, other.owner_id) == 400
    assert await put(dev, None, auth_headers(dev, org.org_id)) == 403
    assert await put(dev, None, auth_headers(other.owner_id, other.org_id)) == 404
    assert await put(dev, org.owner_id) == 200
    rows = (await client.get("/api/v1/settings/repos", headers=owner)).json()
    assert rows[0]["primaryReviewerId"] == str(dev)
    assert rows[0]["secondaryReviewerId"] == str(org.owner_id)
    extra = {"primaryReviewerId": str(dev), "secondApproval": True, "riskPaths": [" app/core/ "]}
    assert (await client.put(url, json=extra, headers=owner)).status_code == 200
    rows = (await client.get("/api/v1/settings/repos", headers=owner)).json()
    assert (rows[0]["secondApproval"], rows[0]["riskPaths"]) == (True, ["app/core/"])


async def test_settings_round_trip(client: AsyncClient, org: SeededOrg) -> None:
    headers = auth_headers(org.owner_id, org.org_id)
    assert (await client.get(f"{BASE}/settings", headers=headers)).json() == {
        "busyLimit": 3,
        "depth": "deep",
        "nightly": NIGHTLY,
    }
    nightly = {**NIGHTLY, "enabled": True, "recipientIds": [str(org.owner_id)], "parts": 2}
    saved = {"busyLimit": 5, "depth": "standard", "nightly": nightly}
    assert (await client.put(f"{BASE}/settings", json=saved, headers=headers)).status_code == 200
    assert (await client.get(f"{BASE}/settings", headers=headers)).json() == saved
    bad = await client.put(f"{BASE}/settings", json={"busyLimit": 0}, headers=headers)
    assert bad.status_code == 422
    # Nobody to tell, and somebody from another org.
    for people in ([], [str(uuid.uuid4())]):
        body = {**saved, "nightly": {**nightly, "recipientIds": people}}
        resp = await client.put(f"{BASE}/settings", json=body, headers=headers)
        assert resp.status_code == 400


async def test_load_counts_prs_and_buds_in_development(
    pg_session_factory: Factory, org: SeededOrg
) -> None:
    dev = await seed_member(pg_session_factory, org.org_id, "dev")
    peer = await seed_member(pg_session_factory, org.org_id, "peer")
    repo = await _repo(pg_session_factory, org.org_id)
    await _pull_request(pg_session_factory, org.org_id, repo, dev)
    await _pull_request(pg_session_factory, org.org_id, repo, dev, state=PRState.MERGED)
    reviewing = await _pull_request(pg_session_factory, org.org_id, repo, peer)
    async with pg_session_factory() as db:
        db.add(
            PRReviewAssignment(
                org_id=org.org_id, pull_request_id=reviewing, reviewer_id=dev, slot="primary",
                load=0, over_limit=False, reason="", rounds=1, requested_at=datetime.now(UTC),
            )
        )  # fmt: skip
        db.add(
            BUDDocument(
                org_id=org.org_id, bud_number=1, title="Mine", status=BUDStatus.DEVELOPMENT,
                assignee_id=dev,
            )
        )  # fmt: skip
        await db.commit()
        repo_ = PRReviewAssignmentRepository(db, org_id=org.org_id)
        assert await repo_.loads([dev, peer], except_pr=uuid.uuid4()) == {dev: 3, peer: 1}
        assert (await repo_.loads([dev], except_pr=reviewing))[dev] == 2


async def test_a_confirmed_miss_teaches_the_next_review(
    client: AsyncClient,
    pg_session_factory: Factory,
    org: SeededOrg,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev = await seed_member(pg_session_factory, org.org_id, "dev")
    repo = await _repo(pg_session_factory, org.org_id)
    pr_id = await _pull_request(pg_session_factory, org.org_id, repo, dev, state=PRState.MERGED)
    async with pg_session_factory() as db:
        pr = await db.get(PullRequest, pr_id)
        assert pr is not None
        bug = Bug(
            org_id=org.org_id, bug_number=1, bud_id=pr.bud_id, title="Refund pays twice",
            reporter_id=dev, status=BugStatus.RESOLVED,
        )  # fmt: skip
        db.add(bug)
        await db.commit()
        bug_id = bug.id

    async def token(_: object) -> str:
        return "t"

    async def diff(*_: object) -> str:
        return "+    return order.total * 2"

    async def answer(*_: object, **kwargs: object) -> ClaudeRunResult:
        assert "order.total * 2" in str(kwargs["prompt"])
        reply = {"pull_request": 1, "category": "correctness", "explanation": "Line 2 doubles it."}
        return ClaudeRunResult(success=True, output=json.dumps(reply))

    monkeypatch.setattr(misses, "AsyncSessionLocal", pg_session_factory)
    monkeypatch.setattr(misses, "get_installation_token", token)
    monkeypatch.setattr(misses.GitHubClient, "get_pr_diff", diff)
    monkeypatch.setattr(misses, "run_agent_for_org_id", answer)
    await misses.suggest_miss(org.org_id, bug_id)
    await misses.suggest_miss(org.org_id, bug_id)

    headers = auth_headers(org.owner_id, org.org_id)
    (row,) = (await client.get(f"{BASE}/misses", headers=headers)).json()
    assert (row["bug_title"], row["category"]) == ("Refund pays twice", "correctness")
    async with pg_session_factory() as db:
        assert (await load_memory(db, org.org_id, repo)).missed == ()

    url = f"{BASE}/misses/{row['id']}/decide"
    outsider = await seed_org(pg_session_factory)
    theirs = auth_headers(outsider.owner_id, outsider.org_id)
    assert (await client.post(url, json={"confirmed": True}, headers=theirs)).status_code == 404
    assert (await client.post(url, json={"confirmed": True}, headers=headers)).status_code == 204
    assert (await client.get(f"{BASE}/misses", headers=headers)).json() == []
    async with pg_session_factory() as db:
        assert (await load_memory(db, org.org_id, repo)).missed == (
            "correctness: Line 2 doubles it.",
        )
        stored = (await db.scalars(select(PRReviewMiss))).all()
        assert MissStatus.CONFIRMED in {m.status for m in stored}


async def test_bud_activity_shows_the_pull_requests_history(
    client: AsyncClient, pg_session_factory: Factory, org: SeededOrg
) -> None:
    dev = await seed_member(pg_session_factory, org.org_id, "dev")
    peer = await seed_member(pg_session_factory, org.org_id, "peer")
    repo = await _repo(pg_session_factory, org.org_id)
    pr_id = await _seed_history(pg_session_factory, org.org_id, repo, dev, peer)
    async with pg_session_factory() as db:
        pr = await db.get(PullRequest, pr_id)
        assert pr is not None
        bud_id = pr.bud_id

    url = f"{BASE}/buds/{bud_id}/activity"
    body = (await client.get(url, headers=auth_headers(dev, org.org_id))).json()

    (row,) = body["pull_requests"]
    assert row["reviewer_name"].startswith("peer") and row["author_name"].startswith("dev")
    assert row["first_response_at"] is not None and row["approved_at"] is None
