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

"""A pull request from opened to testing: the AI first, then a person, then the merge."""

from __future__ import annotations

import pytest
import pytest_asyncio

from app.models.bud import BUDStatus
from app.models.notification import Notification, NotificationType
from app.models.pr_review_assignment import PRReviewAssignment
from app.models.pr_review_finding import FindingSource, FindingStatus
from app.models.pr_review_run import ReviewRunStatus
from app.models.tracked_repository import TrackedRepository
from app.repositories.pr_review_assignment import PRReviewAssignmentRepository
from app.repositories.pr_review_finding import PRReviewFindingRepository
from app.repositories.pr_review_run import PRReviewRunRepository
from app.services.code_review.comments import MARKER
from tests.fakes.claude_runner import FakeClaudeRunner
from tests.fakes.claude_script import AgentScript
from tests.fakes.git_repo import LocalGitRepo, git
from tests.fakes.github import FakeGitHub
from tests.fakes.github_payloads import pull_request_event
from tests.fakes.seed import Factory
from tests.integration.runner_internals.review_support import BUG as BUG_REPORT
from tests.integration.runner_internals.review_support import (
    BUGGY,
    FILE,
    FINDER,
    FIXED,
    VERIFIER,
    ReviewScene,
    build_scene,
    finds,
    script_review,
    votes,
)
from tests.integration.runner_internals.runtime_support import JobRuntime
from tests.integration.runner_internals.stage_support import load_bud, timeline

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def scene(
    app_sessions: Factory,
    fake_github: FakeGitHub,
    job_runtime: JobRuntime,
    git_repo: LocalGitRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> ReviewScene:
    """The seeded org, repository and BUD."""
    return await build_scene(app_sessions, fake_github, job_runtime, git_repo, monkeypatch)


async def _findings(scene: ReviewScene) -> list[tuple[str, str, str]]:
    async with scene.factory() as db:
        repo = PRReviewFindingRepository(db, org_id=scene.org_id)
        return [(f.source, f.title, f.status) for f in await repo.list_for_bud(scene.bud.id)]


async def _runs(scene: ReviewScene) -> list[tuple[int, str, int]]:
    async with scene.factory() as db:
        runs = await PRReviewRunRepository(db, org_id=scene.org_id).list_for_bud(scene.bud.id)
        return [(run.round, run.status, run.posted_count) for run in runs]


async def _assignment(scene: ReviewScene) -> PRReviewAssignment:
    async with scene.factory() as db:
        repo = PRReviewAssignmentRepository(db, org_id=scene.org_id)
        (row,) = await repo.for_pr((await scene.pr()).id)
        return row


async def test_from_opened_to_testing(scene: ReviewScene, stage_claude: FakeClaudeRunner) -> None:
    script_review(stage_claude)
    first = scene.push(BUGGY)

    await scene.pull_request_event("opened", first)

    assert await scene.status() == BUDStatus.CODE_REVIEW
    assert await _runs(scene) == [(1, ReviewRunStatus.COMPLETED, 1)]
    title = str(BUG_REPORT["title"])
    assert await _findings(scene) == [(FindingSource.AI, title, FindingStatus.OPEN)]
    (posted,) = scene.github.reviews
    assert posted["commit_id"] == first
    (comment,) = posted["comments"]
    assert (comment["path"], comment["line"]) == (FILE, 2)
    assert title in comment["body"] and MARKER in comment["body"]
    bud = await load_bud(scene.factory, scene.org_id, scene.bud.id)
    assert [c["file"] for c in bud.code_review_comments or []] == [FILE]
    # The person is asked only once the automated review is up.
    assert scene.github.review_requests == [(scene.full_name, 7, "rita-gh")]
    async with scene.factory() as db:
        rows = await db.execute(
            Notification.__table__.select().where(Notification.user_id == scene.primary)
        )
        assert [r.type for r in rows] == [NotificationType.REVIEW_REQUESTED]

    await scene.review("rita-gh", "changes_requested", first)
    second = scene.push(FIXED)
    await scene.pull_request_event("synchronize", second)

    assert await _findings(scene) == [(FindingSource.AI, title, FindingStatus.FIXED)]
    assert await _runs(scene) == [
        (1, ReviewRunStatus.COMPLETED, 1),
        (2, ReviewRunStatus.COMPLETED, 0),
    ]
    assert len(scene.github.review_requests) == 2
    assert (await _assignment(scene)).rounds == 2

    await scene.review("rita-gh", "approved", second)
    pr = await scene.pr()
    assert (pr.approved_by_user_id, pr.approved_sha) == (scene.primary, second)
    assert await scene.status() == BUDStatus.CODE_REVIEW

    await scene.pull_request_event("closed", second, merged=True)
    assert await scene.status() == BUDStatus.TESTING


async def test_a_merge_without_approval_waits_for_it(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    sha = scene.push(FIXED)
    await scene.pull_request_event("opened", sha)
    await scene.pull_request_event("closed", sha, merged=True)

    assert await scene.status() == BUDStatus.CODE_REVIEW
    events = [e.event_type for e in await timeline(scene.factory, scene.org_id, scene.bud.id)]
    assert "merged_without_approval" in events

    # The author's own word doesn't count.
    await scene.review("octo-dev", "approved", sha)
    assert await scene.status() == BUDStatus.CODE_REVIEW

    await scene.review("sam-gh", "approved", sha)
    assert await scene.status() == BUDStatus.TESTING


async def test_an_approval_does_not_cover_later_commits(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    first = scene.push(FIXED)
    await scene.pull_request_event("opened", first)
    await scene.review("rita-gh", "approved", first)

    second = scene.push(FIXED + "\n\nLIMIT = 3\n")
    await scene.pull_request_event("synchronize", second)
    await scene.pull_request_event("closed", second, merged=True)

    assert await scene.status() == BUDStatus.CODE_REVIEW


async def test_an_approval_survives_a_push_that_leaves_the_change_alone(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    first = scene.push(FIXED)
    await scene.pull_request_event("opened", first)
    await scene.review("rita-gh", "approved", first)
    runs_before = len(stage_claude.runs)

    # The base branch moves on and is merged in: a new commit, the same change.
    scene.git.commit({"docs/notes.md": "Hello\n"}, "Unrelated", "main")
    git(scene.git.work, "checkout", "-q", scene.branch)
    git(scene.git.work, "merge", "-q", "--no-ff", "-m", "Merge main", "main")
    git(scene.git.work, "push", "-q", str(scene.git.origin), scene.branch)
    second = scene.git.head(scene.branch)
    await scene.pull_request_event("synchronize", second)

    assert (await scene.pr()).approved_sha == second
    assert len(stage_claude.runs) == runs_before
    await scene.pull_request_event("closed", second, merged=True)
    assert await scene.status() == BUDStatus.TESTING


async def test_reports_the_verifiers_reject_are_not_posted(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    stage_claude.when(VERIFIER, votes("rejected"))
    stage_claude.when(FINDER, finds(BUG_REPORT))

    await scene.pull_request_event("opened", scene.push(BUGGY))

    assert await _findings(scene) == []
    (posted,) = scene.github.reviews
    assert "No problems found." in posted["body"]


async def test_a_persons_comment_is_tracked_until_its_thread_is_settled(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    sha = scene.push(FIXED)
    await scene.pull_request_event("opened", sha)
    pull = {"number": 7}

    async def comment(comment_id: int, login: str, **extra: object) -> None:
        body = {
            "id": comment_id, "body": "This rounds down", "html_url": "https://x", "path": FILE,
            "line": 2, "user": {"login": login, "id": 9}, "created_at": "2026-10-01T12:00:00Z",
            **extra,
        }  # fmt: skip
        payload = {"action": "created", "comment": body, "pull_request": pull}
        await scene.deliver("pull_request_review_comment", payload)

    await comment(501, "rita-gh")
    # A reply, and the author's own note, are not problems someone caught.
    await comment(502, "rita-gh", in_reply_to_id=501)
    await comment(503, "octo-dev")
    human = (FindingSource.HUMAN, "This rounds down")

    async def from_people() -> list[tuple[str, str, str]]:
        return [f for f in await _findings(scene) if f[0] == FindingSource.HUMAN]

    assert await from_people() == [(*human, FindingStatus.OPEN)]

    async def thread(action: str) -> None:
        payload = pull_request_event(scene.full_name, 7, action=action, merged=False)
        payload["thread"] = {"node_id": "T", "comments": [{"id": 501, "path": FILE, "line": 2}]}
        await scene.deliver("pull_request_review_thread", payload)

    # Resolved with no new commit: turned down. Opened again, then fixed by a push.
    await thread("resolved")
    assert await from_people() == [(*human, FindingStatus.DISMISSED)]
    await thread("unresolved")
    await scene.pull_request_event("synchronize", scene.push(FIXED + "\nROUND = 2\n"))
    await thread("resolved")
    assert await from_people() == [(*human, FindingStatus.FIXED)]


async def test_a_failed_review_still_gets_a_person(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    stage_claude.when(FINDER, AgentScript.crash(stderr="credit balance too low"))

    await scene.pull_request_event("opened", scene.push(BUGGY))

    assert [status for _, status, _ in await _runs(scene)] == [ReviewRunStatus.FAILED]
    assert scene.github.reviews == []
    assert scene.github.review_requests == [(scene.full_name, 7, "rita-gh")]
    async with scene.factory() as db:
        rows = await db.execute(
            Notification.__table__.select().where(Notification.user_id == scene.primary)
        )
        assert "could not run" in rows.one().message


async def test_a_failed_fetch_is_recorded_and_not_tried_forever(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    """The commit never arrives, so it stays newer than the last review."""
    script_review(stage_claude, clean=True)
    first = scene.push(FIXED)
    await scene.pull_request_event("opened", first)
    git(scene.git.origin, "branch", "-D", scene.branch)

    await scene.pull_request_event("synchronize", "f" * 40)

    assert [(r, s) for r, s, _ in await _runs(scene)] == [
        (1, ReviewRunStatus.COMPLETED),
        (2, ReviewRunStatus.FAILED),
    ]


async def test_the_secondary_reviews_when_the_primary_wrote_it(
    scene: ReviewScene, stage_claude: FakeClaudeRunner
) -> None:
    script_review(stage_claude, clean=True)
    async with scene.factory() as db:
        repo = await db.get(TrackedRepository, scene.repo_id)
        assert repo is not None
        repo.primary_reviewer_id = scene.author
        await db.commit()

    await scene.pull_request_event("opened", scene.push(FIXED))

    assignment = await _assignment(scene)
    assert (assignment.reviewer_id, assignment.slot) == (scene.secondary, "secondary")
    assert "wrote it" in assignment.reason
