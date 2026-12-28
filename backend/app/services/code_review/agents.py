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

"""Runs the review's agents: several at once, each retried once, output as JSON."""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import structlog

from app.services.ai_runner import run_agent_for_org_id
from app.services.claude_errors import ClaudeErrorCode
from app.services.claude_runner import ClaudeRunnerConfig, ProgressCallback
from app.services.json_parser import parse_json_response

logger = structlog.get_logger(__name__)

MAX_PARALLEL = 4
_ATTEMPTS = 2


@dataclass
class AgentPool:
    """Runs agents in one checkout and adds up what they cost."""

    org_id: uuid.UUID
    cwd: str
    config: ClaudeRunnerConfig
    progress: ProgressCallback | None = None
    cost_usd: float = 0.0
    last_error: str | None = None
    last_error_code: ClaudeErrorCode | None = None
    _slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_PARALLEL))

    async def ask(self, name: str, prompt: str, *, expect: str) -> dict[str, Any] | None:
        """One agent's JSON answer holding a list at ``expect``; ``None`` if it never gave one."""
        async with self._slots:
            for attempt in range(1, _ATTEMPTS + 1):
                answer = await self._attempt(name, prompt, expect)
                if answer is not None:
                    return answer
                logger.warning("code_review_agent_retry", agent=name, attempt=attempt)
        return None

    async def _attempt(self, name: str, prompt: str, expect: str) -> dict[str, Any] | None:
        try:
            result = await run_agent_for_org_id(
                self.org_id,
                prompt=prompt,
                working_dir=self.cwd,
                config=replace(self.config),
                progress_callback=self.progress,
            )
        except Exception as exc:
            # One reviewer that can't start must not take the others down.
            logger.exception("code_review_agent_crashed", agent=name)
            self.last_error, self.last_error_code = str(exc)[:300], None
            return None
        self.cost_usd += result.cost_usd or 0.0
        if not result.success:
            self.last_error = result.error or "The agent failed"
            self.last_error_code = result.error_code
            return None
        answer = parse_json_response(result.output or "")
        if answer is None or not isinstance(answer.get(expect), list):
            self.last_error = "The agent's answer could not be read"
            self.last_error_code = None
            logger.warning("code_review_agent_bad_output", agent=name, length=len(result.output))
            return None
        return answer


async def gather_named(
    pool: AgentPool, prompts: Sequence[tuple[str, str]], *, expect: str
) -> dict[str, dict[str, Any] | None]:
    """Ask several agents at once; answers by name, ``None`` for those that failed.

    A task group, so a canceled review stops every agent it started.
    """
    async with asyncio.TaskGroup() as group:
        tasks = {
            name: group.create_task(pool.ask(name, prompt, expect=expect))
            for name, prompt in prompts
        }
    return {name: task.result() for name, task in tasks.items()}
