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

"""High-risk pull requests wait for a second person, and open problems hold the BUD."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.models.bud import BUDStatus
from app.models.tracked_repository import TrackedRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from tests.fakes.claude_runner import FakeClaudeRunner
from tests.fakes.git_repo import LocalGitRepo
from tests.fakes.github import FakeGitHub
from tests.fakes.github_payloads import pull_request_event
from tests.fakes.seed import Factory, auth_headers, seed_member
from tests.integration.runner_internals.review_support import (
    BUG,
    BUGGY,
    FINDER,
    FIXED,
    ReviewScene,
    build_scene,
    finds,
    script_review,
    set_login,
)
from tests.integration.runner_internals.runtime_support import JobRuntime
from tests.integration.runner_internals.stage_support import timeline

pytestmark = pytest.mark.integration

BASE = "/api/v1/code-reviews"
REASON = {"reason": "Finance asked for the double refund"}


@pytest_asyncio.fixture
async def scene(
    app_sessions: Factory,
    fake_github: FakeGitHub,
    job_runtime: JobRuntime,
    git_repo: LocalGitRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> ReviewScene:
    """The seeded org, whose repository wants two approvals for high risk."""
    scene = await build_scene(app_sessions, fake_github, job_runtime, git_repo, monkeypatch)
    await _repo(scene, second_approval=True)
    return scene


async def _repo(scene: ReviewScene, **columns: object) -> None:
    async with scene.factory() as db:
        repo = await db.get(TrackedRepository, scene.repo_id)
        assert repo is not None
        for name, value in columns.items():
            setattr(repo, name, value)
        await db.commit()


async def _asked(scene: ReviewScene) -> list[tuple[int, uuid.UUID]]:
    async with scene.factory() as db:
        repo = PRReviewAssignmentRepository(db, org_id=scene.org_id)
        return [(a.place, a.reviewer_id) for a in await repo.for_pr((await scene.pr()).id)]


async def _open(client: AsyncClient, scene: ReviewScene) -> list[dict[str, object]]:
    url = f"{BASE}/buds/{scene.bud.id}/open-problems"
    resp = await client.get(url, headers=auth_headers(scene.author, scene.org_id))
    assert resp.status_code == 200
    rows: list[dict[str, object]] = resp.json()
    return rows


async def _events(scene: ReviewScene) -> list[str]:
    return [e.event_type for e in await timeline(scene.factory, scene.org_id, scene.bud.id)]


async def test_a_high_risk_change_needs_both_reviewers(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    sha = scene.push(FIXED)
    await scene.pull_request_event("opened", sha)

    assert (await scene.pr()).risk_level == "high"  # The file is about refunds.
    assert "Risk: high." in scene.github.reviews[0]["body"]
    assert await _asked(scene) == [(1, scene.primary), (2, scene.secondary)]

    await scene.review("rita-gh", "approved", sha)
    await scene.pull_request_event("closed", sha, merged=True)
    assert await scene.status() == BUDStatus.CODE_REVIEW
    await scene.review("rita-gh", "approved", sha)
    assert await scene.status() == BUDStatus.CODE_REVIEW
    await scene.review("sam-gh", "approved", sha)
    assert await scene.status() == BUDStatus.TESTING


async def test_anyone_can_be_second_when_a_reviewer_wrote_it(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    await _repo(scene, primary_reviewer_id=scene.author)
    outsider = await seed_member(scene.factory, scene.org_id, "olga")
    await set_login(scene.factory, outsider, "olga-gh")
    sha = scene.push(FIXED)
    await scene.pull_request_event("opened", sha)
    assert await _asked(scene) == [(1, scene.secondary)]

    await scene.review("octo-dev", "approved", sha)
    await scene.review("olga-gh", "approved", sha)
    await scene.pull_request_event("closed", sha, merged=True)
    assert await scene.status() == BUDStatus.CODE_REVIEW
    await scene.review("sam-gh", "approved", sha)
    assert await scene.status() == BUDStatus.TESTING


async def test_the_ai_raises_an_ordinary_change(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    stage_claude.when(FINDER, finds(risk="high"))
    sha = scene.git.commit({"app/cart.py": "TOTAL = 1\n"}, "Cart", scene.branch)

    await scene.pull_request_event("opened", sha)

    assert (await scene.pr()).risk_level == "high"
    assert len(await _asked(scene)) == 2


async def test_lowering_the_risk_takes_a_reason_and_somebody_else(
    scene: ReviewScene, stage_claude: FakeClaudeRunner, client: AsyncClient
) -> None:
    script_review(stage_claude, clean=True)
    sha = scene.push(FIXED)
    await scene.pull_request_event("opened", sha)
    await scene.review("rita-gh", "approved", sha)
    await scene.pull_request_event("closed", sha, merged=True)
    url = f"{BASE}/pull-requests/{(await scene.pr()).id}/risk"

    async def put(who: uuid.UUID, reason: str) -> int:
        headers = auth_headers(who, scene.org_id)
        body = {"level": "low", "reason": reason}
        return (await client.put(url, json=body, headers=headers)).status_code

    assert await put(scene.secondary, "ok") == 422
    assert await put(scene.author, "Only a comment changes") == 403
    assert await scene.status() == BUDStatus.CODE_REVIEW
    assert await put(scene.secondary, "Only a comment changes") == 204
    await scene.settle()
    assert await scene.status() == BUDStatus.TESTING
    assert "risk_changed" in await _events(scene)


async def test_an_open_problem_holds_the_bud_until_it_is_closed_with_a_reason(
    scene: ReviewScene, stage_claude: FakeClaudeRunner, client: AsyncClient
) -> None:
    script_review(stage_claude)
    await _repo(scene, second_approval=False)
    sha = scene.push(BUGGY)
    await scene.pull_request_event("opened", sha)
    await scene.review("rita-gh", "approved", sha)
    await scene.pull_request_event("closed", sha, merged=True)

    assert await scene.status() == BUDStatus.CODE_REVIEW
    assert "merged_with_problems" in await _events(scene)
    (row,) = await _open(client, scene)
    assert (row["title"], row["closed_without_reason"]) == (BUG["title"], False)

    url = f"{BASE}/open-problems/{row['id']}/close"
    headers = auth_headers(scene.secondary, scene.org_id)
    assert (await client.post(url, json={"reason": "no"}, headers=headers)).status_code == 422
    assert (await client.post(url, json=REASON, headers=headers)).status_code == 204
    await scene.settle()
    assert (await client.post(url, json=REASON, headers=headers)).status_code == 409

    assert await _open(client, scene) == []
    ((number, _comment, text),) = scene.github.replies
    assert number == 7 and REASON["reason"] in text
    assert await scene.status() == BUDStatus.TESTING


async def test_resolving_the_thread_alone_is_not_a_reason(
    scene: ReviewScene, stage_claude: FakeClaudeRunner, client: AsyncClient
) -> None:
    script_review(stage_claude)
    await _repo(scene, second_approval=False)
    sha = scene.push(BUGGY)
    await scene.pull_request_event("opened", sha)
    comment_id = scene.github.reviews[0]["id"] * 100 + 1

    async def thread(action: str, *replies: dict[str, object]) -> None:
        payload = pull_request_event(scene.full_name, 7, action=action, merged=False)
        first = {"id": comment_id, "path": "app/refunds.py", "line": 2}
        payload["thread"] = {"node_id": "T", "comments": [first, *replies]}
        await scene.deliver("pull_request_review_thread", payload)

    await thread("resolved")
    (row,) = await _open(client, scene)
    assert row["closed_without_reason"] is True
    answer = {"id": 9, "body": "Finance asked for it", "user": {"login": "rita-gh", "id": 9}}
    await thread("unresolved", answer)
    await thread("resolved", answer)
    assert await _open(client, scene) == []
