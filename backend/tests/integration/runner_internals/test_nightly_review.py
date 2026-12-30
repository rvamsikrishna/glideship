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

"""A night's review from the schedule to the Slack message and the decision."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

from app.models.bug import Bug
from app.models.nightly_review import NightlyProblem, NightlyReviewRun
from app.models.notification import NotificationType
from app.services.nightly_review import runner
from app.services.nightly_review.scheduler import announce_tick, review_tick
from tests.fakes.claude_runner import FakeClaudeRunner
from tests.fakes.claude_script import AgentScript
from tests.fakes.git_repo import LocalGitRepo
from tests.fakes.github import FakeGitHub
from tests.fakes.seed import Factory, auth_headers, seed_member, seed_repo
from tests.integration.board_notify_support import Slack, fake_slack, link_slack, notes
from tests.integration.runner_internals.review_support import BUG, BUGGY, FILE, finds, votes
from tests.integration.runner_internals.stage_support import seed_agent_org, set_org_config

pytestmark = pytest.mark.integration

URL = "/api/v1/code-reviews/nightly"
FINDER = "You review a part of an existing codebase."
VERIFIER = "You check reports about existing code"
# Wednesday, in an org on UTC.
NIGHT = datetime(2030, 3, 13, 2, 0, tzinfo=UTC)
MORNING = datetime(2030, 3, 13, 9, 0, tzinfo=UTC)


@dataclass
class Night:
    """An org with one repository, a senior on the list and somebody who isn't."""

    factory: Factory
    slack: Slack
    org_id: uuid.UUID
    owner: uuid.UUID
    senior: uuid.UUID
    other: uuid.UUID
    slack_id: str

    async def switch(self, **over: object) -> None:
        """Save the settings, on unless said otherwise."""
        nightly = {"enabled": True, "recipientIds": [str(self.senior)], **over}
        config = {"timezone": "UTC", "code_review": {"nightly": nightly}}
        await set_org_config(self.factory, self.org_id, config)

    async def runs(self) -> list[NightlyReviewRun]:
        """Every run, oldest first."""
        async with self.factory() as db:
            stmt = select(NightlyReviewRun).where(NightlyReviewRun.org_id == self.org_id)
            return list(await db.scalars(stmt.order_by(NightlyReviewRun.created_at)))

    async def problems(self) -> list[NightlyProblem]:
        """Every problem found."""
        async with self.factory() as db:
            stmt = select(NightlyProblem).where(NightlyProblem.org_id == self.org_id)
            return list(await db.scalars(stmt))


@pytest_asyncio.fixture
async def night(
    app_sessions: Factory,
    fake_github: FakeGitHub,
    git_repo: LocalGitRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> Night:
    """The org, with a bug that has been on main for a while."""

    async def keep_local_origin(**_: object) -> None:
        """The app would point ``origin`` at github.com."""

    monkeypatch.setattr(runner, "refresh_origin_tokens", keep_local_origin)
    org = await seed_agent_org(app_sessions, github=fake_github)
    git_repo.commit({FILE: BUGGY}, "Refunds")
    await seed_repo(app_sessions, org.org_id, git_repo)
    senior = await seed_member(app_sessions, org.org_id, "rita")
    other = await seed_member(app_sessions, org.org_id, "olga")
    slack = fake_slack(monkeypatch, app_sessions)
    ids = await link_slack(app_sessions, org.org_id, senior, other)
    made = Night(app_sessions, slack, org.org_id, org.owner_id, senior, other, ids[senior])
    await made.switch()
    return made


def _script(claude: FakeClaudeRunner, verdict: str = "confirmed") -> None:
    claude.when(VERIFIER, votes(verdict))
    claude.when(FINDER, finds(BUG))


async def test_a_night_ends_in_one_message_to_the_people_on_the_list(
    night: Night, stage_claude: FakeClaudeRunner, client: AsyncClient
) -> None:
    _script(stage_claude)
    await review_tick(NIGHT - timedelta(minutes=5))
    assert await night.runs() == []

    # Two backends at the same minute, then a later tick.
    await asyncio.gather(review_tick(NIGHT), review_tick(NIGHT))
    await review_tick(NIGHT + timedelta(minutes=30))
    (run,) = await night.runs()
    assert (run.status, run.found_count, run.error) == ("completed", 1, None)
    assert FILE in run.files
    assert all(call.tool != "Write" for call in stage_claude.tool_calls())

    await announce_tick(NIGHT + timedelta(hours=1))
    assert night.slack.pending == []
    await asyncio.gather(announce_tick(MORNING), announce_tick(MORNING))
    await announce_tick(MORNING + timedelta(minutes=1))
    await night.slack.flush()
    ((who, text),) = night.slack.posts
    assert who == night.slack_id
    assert str(BUG["title"]) in text and f"{FILE}:2" in text and "/learnings" in text
    (note,) = await notes(night.factory, night.senior)
    assert note.type == NotificationType.NIGHTLY_PROBLEMS
    assert await notes(night.factory, night.other) == []


async def test_only_the_list_and_admins_see_the_problems_and_one_person_takes_each(
    night: Night, stage_claude: FakeClaudeRunner, client: AsyncClient
) -> None:
    _script(stage_claude)
    await review_tick(NIGHT)
    senior, other, owner = (
        auth_headers(who, night.org_id) for who in (night.senior, night.other, night.owner)
    )

    hidden = (await client.get(URL, headers=other)).json()
    assert (hidden["can_decide"], hidden["problems"], hidden["last_runs"]) == (False, [], [])
    assert len((await client.get(URL, headers=owner)).json()["problems"]) == 1
    (row,) = (await client.get(URL, headers=senior)).json()["problems"]
    assert (row["title"], row["file"], row["line"]) == (BUG["title"], FILE, 2)
    assert row["url"].endswith(f"{FILE}#L2")

    url = f"{URL}/{row['id']}"
    assert (await client.post(f"{url}/pick-up", headers=other)).status_code == 404
    taken = await client.post(f"{url}/pick-up", headers=senior)
    assert taken.status_code == 200
    assert (await client.post(f"{url}/pick-up", headers=owner)).status_code == 409
    async with night.factory() as db:
        bug = await db.get(Bug, uuid.UUID(taken.json()["bug_id"]))
        assert bug is not None
        assert (bug.title, bug.assignee_id) == (BUG["title"], night.senior)
        assert FILE in (bug.description or "")
    assert (await client.get(URL, headers=senior)).json()["problems"] == []


async def test_a_dismissed_problem_does_not_come_back(
    night: Night, stage_claude: FakeClaudeRunner, client: AsyncClient
) -> None:
    _script(stage_claude)
    await review_tick(NIGHT)
    (problem,) = await night.problems()
    headers = auth_headers(night.senior, night.org_id)
    url = f"{URL}/{problem.id}/dismiss"
    assert (await client.post(url, json={"reason": ""}, headers=headers)).status_code == 422
    body = {"reason": "Finance asked for the double refund"}
    assert (await client.post(url, json=body, headers=headers)).status_code == 204

    await review_tick(NIGHT + timedelta(days=1))
    assert [run.found_count for run in await night.runs()] == [1, 0]
    assert len(await night.problems()) == 1


async def test_nothing_runs_until_it_is_switched_on(
    night: Night, stage_claude: FakeClaudeRunner
) -> None:
    await night.switch(enabled=False)
    await review_tick(NIGHT)
    assert await night.runs() == [] and stage_claude.runs == []


async def test_a_quiet_night_sends_nothing(night: Night, stage_claude: FakeClaudeRunner) -> None:
    _script(stage_claude, "rejected")
    await review_tick(NIGHT)
    await announce_tick(MORNING)
    await night.slack.flush()
    assert night.slack.posts == [] and await night.problems() == []


async def test_a_failed_night_leaves_the_files_unread(
    night: Night, stage_claude: FakeClaudeRunner
) -> None:
    stage_claude.when(FINDER, AgentScript.crash(stderr="credit balance too low"))
    await review_tick(NIGHT)
    (run,) = await night.runs()
    assert run.status == "failed" and run.error
    await announce_tick(MORNING)
    await night.slack.flush()
    assert night.slack.posts == []
