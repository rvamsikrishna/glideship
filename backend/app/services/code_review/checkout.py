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

"""Checks a pull request out into its own worktree, safely.

The PR's content is written by whoever opened it, and an agent CLI started
inside a checkout obeys files it finds there: hooks and MCP servers in
``.claude`` / ``.mcp.json``, instructions in ``CLAUDE.md``. So those come from
the base branch or not at all, git hooks stay off, and symlinks are written
as plain text files so none can point outside the checkout.
"""

import os
import shutil
import uuid
from pathlib import Path, PurePosixPath

import structlog

from app.core.paths import PathTraversalError, rmtree_strictly_under, safe_join
from app.services.code_review.types import ReviewError, ReviewTarget
from app.services.git_operations import run_git
from app.services.managed_worktrees import prepare_worktrees_dir, worktree_path

logger = structlog.get_logger(__name__)

GUIDANCE_FILES = ("CLAUDE.md", "AGENTS.md", "REVIEW.md")
_FETCH_TIMEOUT = 180
_AGENT_DIRS = frozenset({".claude", ".codex", ".copilot", ".gemini", ".cursor"})
_AGENT_FILES = frozenset(
    {
        ".mcp.json",
        "claude.md",
        "claude.local.md",
        "agents.md",
        "agents.override.md",
        "gemini.md",
        "review.md",
        "copilot-instructions.md",
    }
)
_SAFE_CHECKOUT = ["-c", "core.symlinks=false", "-c", f"core.hooksPath={os.devnull}"]


async def git(args: list[str], cwd: str, *, timeout: int = 60) -> str:
    """Run git and return its output, or raise :class:`ReviewError`."""
    command = next((a for a in args if a[0] != "-" and "=" not in a), args[0])
    try:
        out, err, code = await run_git(args, cwd=cwd, timeout=timeout)
    except (OSError, TimeoutError) as exc:
        raise ReviewError(f"git {command} did not finish: {type(exc).__name__}") from exc
    if code != 0:
        # The remote URL can carry a token, so git's own message is only logged
        # by its shape and never shown.
        logger.warning("code_review_git_failed", command=command, code=code, stderr_len=len(err))
        raise ReviewError(f"git {command} failed (exit code {code})")
    return out


async def _try_git(args: list[str], cwd: str, *, timeout: int = 60) -> str | None:
    try:
        return await git(args, cwd, timeout=timeout)
    except ReviewError:
        return None


async def fetch_commits(target: ReviewTarget) -> tuple[str, str]:
    """Fetch the PR; return its head commit and where it left the base branch."""
    repo = target.repo_path
    head_ref = f"refs/glideship/review/pr-{target.number}"
    fetched = await _try_git(
        ["fetch", "--no-tags", "origin", f"+refs/pull/{target.number}/head:{head_ref}"],
        repo,
        timeout=_FETCH_TIMEOUT,
    )
    if fetched is None:
        # Not a GitHub remote, or no PR refs there: the branch is the same commit.
        await git(
            ["fetch", "--no-tags", "origin", f"+refs/heads/{target.head_branch}:{head_ref}"],
            repo,
            timeout=_FETCH_TIMEOUT,
        )
    base_tip = await fetch_branch(repo, target.base_branch)
    head = await git(["rev-parse", "--verify", f"{head_ref}^{{commit}}"], repo)
    base = await git(["merge-base", base_tip, head], repo)
    return head, base


async def read_diff(repo_path: str, base: str, head: str, paths: tuple[str, ...] = ()) -> str:
    """The diff from ``base`` to ``head`` with generous context."""
    args = ["-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff"]
    args += ["--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "-M", "-U10", base, head]
    if paths:
        args += ["--", *(f":(literal){p}" for p in paths)]
    return await git(args, repo_path, timeout=120)


async def commit_exists(repo_path: str, sha: str) -> bool:
    """Whether the clone still has ``sha``."""
    return await _try_git(["cat-file", "-e", f"{sha}^{{commit}}"], repo_path) is not None


async def fetch_branch(repo_path: str, branch: str) -> str:
    """Fetch a branch; return the commit it points at."""
    ref = f"refs/remotes/origin/{branch}"
    await git(
        ["fetch", "--no-tags", "origin", f"+refs/heads/{branch}:{ref}"],
        repo_path,
        timeout=_FETCH_TIMEOUT,
    )
    return await git(["rev-parse", "--verify", f"{ref}^{{commit}}"], repo_path)


async def add_checkout(repo_path: str, name: str, head: str) -> Path:
    """A detached worktree of ``head``, unique to this run."""
    await prepare_worktrees_dir(repo_path)
    path = worktree_path(repo_path, f"review-{name}-{uuid.uuid4().hex[:8]}")
    path.parent.mkdir(parents=True, exist_ok=True)
    await git(
        [*_SAFE_CHECKOUT, "worktree", "add", "--detach", str(path), head],
        repo_path,
        timeout=_FETCH_TIMEOUT,
    )
    return path


async def remove_checkout(repo_path: str, path: Path) -> None:
    """Remove a review worktree. Never raises."""
    try:
        await _try_git(["worktree", "remove", "--force", str(path)], repo_path)
        if path.exists():
            rmtree_strictly_under(path, path.parent)
            await _try_git(["worktree", "prune"], repo_path)
    except OSError as exc:
        logger.warning("code_review_cleanup_failed", path=str(path), error=str(exc)[:200])


def is_agent_config(path: str) -> bool:
    """Whether an agent CLI would act on ``path`` rather than just read it."""
    parts = PurePosixPath(path.lower()).parts
    return bool(parts) and (parts[-1] in _AGENT_FILES or bool(_AGENT_DIRS.intersection(parts)))


async def drop_agent_config(repo_path: str, checkout: Path, base: str) -> None:
    """Take out every agent config file, putting instructions back from the base."""
    listed = await git(["-c", "core.quotePath=false", "ls-files"], str(checkout))
    for name in listed.splitlines():
        if not is_agent_config(name):
            continue
        try:
            file = safe_join(checkout, name)
        except PathTraversalError:
            continue
        file.unlink(missing_ok=True)
        if PurePosixPath(name).name in GUIDANCE_FILES:
            text = await _try_git(["show", f"{base}:{name}"], repo_path)
            if text is not None:
                file.write_text(text, encoding="utf-8")
    for folder in _AGENT_DIRS:
        shutil.rmtree(checkout / folder, ignore_errors=True)


async def base_guidance(
    repo_path: str, base: str, changed: tuple[str, ...]
) -> tuple[tuple[str, str], ...]:
    """The team's instruction files that cover the changed paths, from the base branch."""
    covering = {""}
    for path in changed:
        covering.update(str(p) for p in PurePosixPath(path).parents if str(p) != ".")
    tree = await git(
        ["-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", base], repo_path
    )
    found: list[tuple[str, str]] = []
    for path in sorted(tree.splitlines(), key=lambda p: (p.count("/"), p)):
        folder, _, name = path.rpartition("/")
        if name not in GUIDANCE_FILES or folder not in covering:
            continue
        text = await _try_git(["show", f"{base}:{path}"], repo_path)
        if text:
            found.append((path, text))
    return tuple(found)
