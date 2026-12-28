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

"""The code review stage of a BUD, run as a review of each of its pull requests.

A BUD that has no open pull request to read keeps the earlier behaviour: one
agent over the local commits, handled by :class:`BudAgentSubject`.
"""

import json
import uuid
from dataclasses import replace
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal
from app.models.bud_agent_task import BUDAgentTask
from app.models.organization import AIProvider
from app.repositories.organization import OrganizationRepository
from app.repositories.pr_review_run import PRReviewRunRepository
from app.schemas.jobs import BUDAgentTaskPayload
from app.services.agents.subject import AgentLaunch, AgentPrompt
from app.services.bud_agent_handler import BudAgentSubject
from app.services.claude_runner import (
    ClaudeRunResult,
    MCPServerConfig,
    ProgressCallback,
)
from app.services.code_review.runner import ReviewContext, ReviewTotals, review_targets
from app.services.code_review.targets import load_targets
from app.services.code_review.trigger import after_ai_review
from app.services.code_review.types import ReviewTarget
from app.services.github_remote_refresh import refresh_origin_tokens
from app.services.org_settings import get_code_review_settings

logger = structlog.get_logger(__name__)

CODE_REVIEW_TASK = "code_review"
# Reading is all a reviewer needs. Without a shell or the network, text in a
# pull request that talks an agent into something has nothing to act with.
READ_ONLY_TOOLS = ("Read", "Grep", "Glob")
_MIN_TURNS = 40


async def is_code_review_task(payload: BUDAgentTaskPayload) -> bool:
    """Whether the queued task is a code review."""
    async with AsyncSessionLocal() as db:
        task = await db.get(BUDAgentTask, uuid.UUID(payload.task_id))
        return task is not None and task.task_type == CODE_REVIEW_TASK


class CodeReviewSubject(BudAgentSubject):
    """Reviews a BUD's open pull requests, then hands over to a person."""

    def __init__(self, job_id: str, payload: BUDAgentTaskPayload) -> None:
        super().__init__(job_id, payload)
        self.targets: list[ReviewTarget] = []
        self.totals = ReviewTotals()

    async def build_prompt(self, db: AsyncSession) -> AgentPrompt:
        """Find the pull requests; the reviewers' own prompts are built per PR."""
        self.targets = await load_targets(db, self.org_id, self.bud)
        if not self.targets:
            return await super().build_prompt(db)
        return AgentPrompt(text=self.skill.prompt, working_dir=self.targets[0].repo_path)

    def session_for_run(self) -> tuple[uuid.UUID | None, bool]:
        """No shared CLI session: several agents run at once, each on its own."""
        if self.targets:
            return None, False
        return super().session_for_run()

    async def prepare(
        self, db: AsyncSession, prompt: AgentPrompt, mcp: MCPServerConfig | None
    ) -> AgentLaunch:
        """The usual preparation, with the agents limited to reading."""
        launch = await super().prepare(db, prompt, mcp)
        if not self.targets:
            return launch
        await refresh_origin_tokens(
            working_dirs=[t.repo_path for t in self.targets], org_id=self.org_id, db=db
        )
        org = await OrganizationRepository(db).get_by_id(self.org_id)
        provider = (org.ai_provider if org else None) or AIProvider.claude
        turns = launch.config.max_turns
        config = replace(
            launch.config,
            max_turns=max(turns, _MIN_TURNS) if turns > 0 else 0,
            builtin_tools=list(READ_ONLY_TOOLS) if provider is AIProvider.claude else None,
        )
        return replace(launch, config=config)

    async def run_agents(
        self, db: AsyncSession, launch: AgentLaunch, progress: ProgressCallback
    ) -> ClaudeRunResult | None:
        """Review every pull request; fails only when none could be reviewed."""
        if not self.targets:
            return None
        org = await OrganizationRepository(db).get_by_id(self.org_id)
        context = ReviewContext(
            org_id=self.org_id,
            task_id=self.task_id,
            bud=self.bud,
            config=launch.config,
            guide=self.skill.prompt,
            depth=get_code_review_settings(org.config if org else None).depth,
            progress=progress,
        )
        self.totals = await review_targets(db, context, self.targets)
        # A failed review rolled the session back, which expires its rows.
        await db.refresh(self.task)
        totals = self.totals
        done = totals.reviewed + totals.unchanged
        return ClaudeRunResult(
            success=done > 0,
            output=json.dumps(self._summary()),
            cost_usd=totals.cost_usd,
            error="; ".join(totals.errors) or None,
            error_code=totals.error_code if done == 0 else None,
        )

    def _summary(self) -> dict[str, Any]:
        totals = self.totals
        return {
            "section": "test_plan_md",
            "comment_count": totals.comments,
            "parse_ok": True,
            "parse_failure_reason": None,
            "pull_requests_reviewed": totals.reviewed,
            "pull_requests_unchanged": totals.unchanged,
            "errors": totals.errors,
        }

    async def handle_output(self, db: AsyncSession, output: str) -> dict[str, Any] | None:
        """Keep the test ideas for the testing stage; findings are already saved."""
        if not self.targets:
            return await super().handle_output(db, output)
        await db.refresh(self.bud)
        totals = self.totals
        if totals.automation_test_plans or totals.manual_test_plans:
            meta = dict(self.bud.metadata_ or {})
            meta["automation_test_plan_md"] = "\n\n".join(totals.automation_test_plans)
            meta["manual_test_plan_md"] = "\n\n".join(totals.manual_test_plans)
            self.bud.metadata_ = meta
        return self._summary()

    # ── however it ended, a person is next ───────────────────────────

    async def after_success(self) -> None:
        """Record the timeline event, then ask the reviewers."""
        await super().after_success()
        await self._hand_over(failed=False)

    async def record_failure(
        self, db: AsyncSession, error: str, error_code: str | None = None
    ) -> None:
        """Record it, then ask the reviewers anyway."""
        await super().record_failure(db, error, error_code)
        await self._hand_over(failed=True)

    async def record_cancel(self, reason: str) -> None:
        """Record it, then ask the reviewers anyway."""
        await super().record_cancel(reason)
        await self._hand_over(failed=True)

    async def record_crash(self, exc: Exception) -> None:
        """Record it, then ask the reviewers anyway."""
        await super().record_crash(exc)
        await self._hand_over(failed=True)

    async def _hand_over(self, *, failed: bool) -> None:
        """Never raises: the review's own result is already recorded."""
        try:
            async with AsyncSessionLocal() as db:
                await PRReviewRunRepository(db, org_id=self.org_id).close_unfinished(
                    self.bud_id, "The review was stopped before it finished"
                )
                await db.commit()
                await after_ai_review(db, self.org_id, self.bud_id, failed=failed)
        except Exception:
            logger.exception("code_review_hand_over_failed", bud_id=str(self.bud_id))
