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

"""Everything reviewers read, laid out in one folder of the PR's checkout.

Reviewers get files rather than pasted text: a prompt travels on the command
line, which has a size limit, and several reviewers can share the same files.
"""

import shutil
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from app.services.code_review.checkout import (
    add_checkout,
    base_guidance,
    commit_exists,
    drop_agent_config,
    fetch_commits,
    read_diff,
    remove_checkout,
)
from app.services.code_review.patch import chunk_files, diff_hash, parse_diff
from app.services.code_review.types import FileDiff, ReviewError, ReviewTarget, ReviewWorkspace

MATERIAL_DIR = ".glideship-review"
_GUIDANCE_LIMIT = 40_000


def material_file(name: str) -> str:
    """The path of a review file, as reviewers are told it."""
    return f"{MATERIAL_DIR}/{name}"


@asynccontextmanager
async def open_workspace(
    target: ReviewTarget, *, since: str | None = None
) -> AsyncIterator[ReviewWorkspace]:
    """Check the PR out and write its review material; always cleaned up after.

    ``since`` is the last reviewed commit, for a diff of only what's new.
    """
    head, base = await fetch_commits(target)
    files = parse_diff(await read_diff(target.repo_path, base, head))
    if not files:
        raise ReviewError("The pull request has no changes to review")
    checkout = await add_checkout(target.repo_path, str(target.number), head)
    try:
        await drop_agent_config(target.repo_path, checkout, base)
        folder = checkout / MATERIAL_DIR
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        reviewed = tuple(f for f in files if not f.skipped)
        yield ReviewWorkspace(
            path=checkout,
            head_sha=head,
            base_sha=base,
            diff_hash=diff_hash(files),
            files=files,
            chunks=_write_diff(folder, files),
            guidance=await _write_guidance(target.repo_path, folder, base, reviewed),
            incremental=await _write_since(target.repo_path, folder, since, head, reviewed),
        )
    finally:
        await remove_checkout(target.repo_path, checkout)


def write_material(workspace: ReviewWorkspace, name: str, text: str) -> str:
    """Add a file to the review folder; returns the path reviewers use."""
    (workspace.path / MATERIAL_DIR / name).write_text(text, encoding="utf-8")
    return material_file(name)


def _write_diff(folder: Path, files: Sequence[FileDiff]) -> tuple[str, ...]:
    """The annotated diff in one or more parts, and the list of changed files."""
    listing = [
        f"{f.path}  +{f.added} -{f.removed}" + ("  (not reviewed: generated)" if f.skipped else "")
        for f in files
    ]
    (folder / "files.txt").write_text("\n".join(listing), encoding="utf-8")
    names: list[str] = []
    for number, chunk in enumerate(chunk_files([f for f in files if not f.skipped]), start=1):
        name = f"diff-{number}.txt"
        (folder / name).write_text(chunk, encoding="utf-8")
        names.append(material_file(name))
    return tuple(names)


async def _write_guidance(
    repo_path: str, folder: Path, base: str, files: Sequence[FileDiff]
) -> tuple[str, ...]:
    """The team's own instructions, read from the base branch."""
    sections: list[str] = []
    room = _GUIDANCE_LIMIT
    for path, text in await base_guidance(repo_path, base, tuple(f.path for f in files)):
        if room <= 0:
            break
        sections.append(f"##### {path}\n\n{text[:room]}")
        room -= len(text)
    if not sections:
        return ()
    (folder / "team-rules.md").write_text("\n\n".join(sections), encoding="utf-8")
    return (material_file("team-rules.md"),)


async def _write_since(
    repo_path: str, folder: Path, since: str | None, head: str, files: Sequence[FileDiff]
) -> str | None:
    """What changed since the last review, limited to files the PR touches."""
    if since is None or since == head or not await commit_exists(repo_path, since):
        return None
    diff = await read_diff(repo_path, since, head, tuple(f.path for f in files))
    changed = parse_diff(diff)
    if not changed:
        return None
    text = "\n\n".join(f.text for f in changed)
    (folder / "since-last-review.txt").write_text(text, encoding="utf-8")
    return material_file("since-last-review.txt")
