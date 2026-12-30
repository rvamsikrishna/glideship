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

"""A repository with two reviewers, and GitHub's events about one pull request."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from app.models.bud import BUDDocument, BUDStatus
from app.models.pull_request import PullRequest
from app.models.tracked_repository import TrackedRepository
from app.models.user import User
from app.repositories.pull_request import PullRequestRepository
from app.services import bud_agent_handler, job_queue
from app.services.code_review import subject
from app.services.github_webhook_handler import handle_github_event
from tests.fakes.claude_runner import FakeClaudeRunner
from tests.fakes.claude_script import AgentScript
from tests.fakes.git_repo import LocalGitRepo, git
from tests.fakes.github import FakeGitHub
from tests.fakes.github_payloads import pull_request_event
from tests.fakes.seed import Factory, seed_member, seed_repo
from tests.integration.runner_internals.runtime_support import JobRuntime
from tests.integration.runner_internals.stage_support import add_bud, load_bud, seed_agent_org

FINDER = "You review one pull request."
VERIFIER = "You check review reports"
FOLLOW_UP = "Decide which of\nthe earlier findings"
FILE = "app/refunds.py"
BUGGY = "def refund(order):\n    return order.total * 2\n"
FIXED = "def refund(order):\n    return order.total\n"
BUG = {
    "file": FILE,
    "line": 2,
    "severity": "important",
    "category": "correctness",
    "title": "Refund pays the shopper twice the total",
    "body": "Any refund returns double the order total. Return `order.total`.",
    "evidence": f"{FILE}:2",
}


def finds(*findings: dict[str, Any], risk: str | None = None) -> AgentScript:
    """A reviewer that reports ``findings``, and how risky the change is if asked."""
    answer: dict[str, Any] = {"findings": list(findings)}
    if risk:
        answer["risk"] = {"level": risk, "reason": "Refunds go out wrong"}
    return AgentScript.ok(json.dumps(answer))


def votes(verdict: str) -> AgentScript:
    """A verifier or follow-up check with one verdict on the first report."""
    return AgentScript.ok(json.dumps({"verdicts": [{"id": "F1", "verdict": verdict}]}))


@dataclass
class ReviewScene:
    """One BUD in development whose only repository has two reviewers."""

    factory: Factory
    github: FakeGitHub
    runtime: JobRuntime
    git: LocalGitRepo
    org_id: uuid.UUID
    repo_id: uuid.UUID
    bud: BUDDocument
    author: uuid.UUID
    primary: uuid.UUID
    secondary: uuid.UUID
    full_name: str
    number: int = 7

    @property
    def branch(self) -> str:
        """The pull request's branch."""
        return f"bud-{self.bud.bud_number:03d}/refunds"

    def push(self, text: str) -> str:
        """Commit ``text`` as the changed file on the PR's branch."""
        return self.git.commit({FILE: text}, "Refund orders", self.branch)

    async def pull_request_event(self, action: str, sha: str, *, merged: bool = False) -> None:
        """Deliver a ``pull_request`` event and wait for the review it starts."""
        payload = pull_request_event(
            self.full_name,
            self.number,
            action=action,
            merged=merged,
            head=self.branch,
            head_sha=sha,
            title="Refund orders",
            author="octo-dev",
        )
        await self.deliver("pull_request", payload)

    async def review(self, login: str, state: str, sha: str, action: str = "submitted") -> None:
        """Deliver a person's review."""
        payload = pull_request_event(
            self.full_name, self.number, action=action, merged=False, head_sha=sha
        )
        payload["review"] = {
            "id": 1,
            "state": state,
            "body": "",
            "user": {"login": login, "id": 9},
            "commit_id": sha,
        }
        await self.deliver("pull_request_review", payload)

    async def deliver(self, event: str, payload: dict[str, Any]) -> None:
        """Handle one event, then let every job it queued finish."""
        async with self.factory() as db:
            repo = await db.get(TrackedRepository, self.repo_id)
            assert repo is not None
            await handle_github_event(self.org_id, repo, event, payload, db)
        await self.settle()

    async def settle(self) -> None:
        """Wait until no job is queued or running, including ones a review started."""
        for job_id in list(job_queue._job_store):
            await self.runtime.wait(job_id, timeout=60)
        await asyncio.sleep(0)
        if any(job_queue.is_job_running(job_id) for job_id in list(job_queue._job_store)):
            await self.settle()

    async def pr(self) -> PullRequest:
        """A fresh read of the pull request."""
        async with self.factory() as db:
            repo = PullRequestRepository(db, org_id=self.org_id)
            row = await repo.get_by_github_pr_id(10_000 + self.number)
            assert row is not None
            return row

    async def status(self) -> BUDStatus:
        """Where the BUD is now."""
        return (await load_bud(self.factory, self.org_id, self.bud.id)).status


async def set_login(factory: Factory, user_id: uuid.UUID, login: str) -> None:
    """Give a member a GitHub username."""
    async with factory() as db:
        user = await db.get(User, user_id)
        assert user is not None
        user.github_username = login
        await db.commit()


async def build_scene(
    factory: Factory,
    github: FakeGitHub,
    runtime: JobRuntime,
    repo: LocalGitRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> ReviewScene:
    """Seed the org, its people, the repository and the BUD."""

    async def keep_local_origin(**_: Any) -> None:
        """The app would point ``origin`` at github.com."""

    monkeypatch.setattr(subject, "refresh_origin_tokens", keep_local_origin)
    monkeypatch.setattr(bud_agent_handler, "refresh_origin_tokens", keep_local_origin)
    org = await seed_agent_org(factory, github=github)
    full_name = f"acme/{repo.name}"
    github.add_repo(full_name)
    author = await seed_member(factory, org.org_id, "dev")
    primary = await seed_member(factory, org.org_id, "rita")
    secondary = await seed_member(factory, org.org_id, "sam")
    for user_id, login in ((author, "octo-dev"), (primary, "rita-gh"), (secondary, "sam-gh")):
        await set_login(factory, user_id, login)
    repo_id = await seed_repo(factory, org.org_id, repo, full_name=full_name)
    async with factory() as db:
        row = await db.get(TrackedRepository, repo_id)
        assert row is not None
        row.primary_reviewer_id, row.secondary_reviewer_id = primary, secondary
        await db.commit()
    bud = await add_bud(
        factory,
        org.org_id,
        status=BUDStatus.DEVELOPMENT,
        assignee_id=author,
        impacted_repos=[{"repo_id": str(repo_id), "repo_name": repo.name}],
    )
    scene = ReviewScene(
        factory, github, runtime, repo, org.org_id, repo_id, bud, author, primary, secondary,
        full_name,
    )  # fmt: skip
    git(repo.work, "checkout", "-q", "-b", scene.branch, "main")
    return scene


def script_review(claude: FakeClaudeRunner, *, fixed: str = "fixed", clean: bool = False) -> None:
    """The correctness reviewer reports the bug unless ``clean``; verifiers agree."""
    claude.when(VERIFIER, votes("confirmed"))
    claude.when(FOLLOW_UP, votes(fixed))
    claude.when("You look for code that does the wrong thing.", finds() if clean else finds(BUG))
    claude.when(FINDER, finds())
    # The testing stage's own agent, once the BUD gets there.
    claude.when("generating structured test cases", AgentScript.ok("{}"))
