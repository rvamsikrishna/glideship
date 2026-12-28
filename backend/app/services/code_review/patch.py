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

"""Turns ``git diff`` output into files a reviewer can read and cite.

Each changed file is rewritten with its new-side line numbers in the margin,
so reviewers quote real line numbers instead of counting from a hunk header,
and with the set of lines GitHub will accept an inline comment on.
"""

import hashlib
import re
from collections.abc import Iterator, Sequence
from pathlib import PurePosixPath

from app.services.code_review.types import FileDiff

# GitHub shows three lines of context and only accepts comments inside it.
GITHUB_CONTEXT = 3
CHUNK_LINES = 1200
MAX_CHUNKS = 4

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_LOCKFILES = frozenset(
    {
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lockb",
        "poetry.lock",
        "uv.lock",
        "pipfile.lock",
        "cargo.lock",
        "gemfile.lock",
        "composer.lock",
        "go.sum",
        "pubspec.lock",
        "podfile.lock",
    }
)
_GENERATED_SUFFIXES = (".min.js", ".min.css", ".map", ".snap", ".svg", ".pb.go", "_pb2.py")
_GENERATED_DIRS = frozenset({"node_modules", "vendor", "dist", "__snapshots__", ".yarn"})


def is_generated(path: str) -> bool:
    """Whether ``path`` is a lockfile or build output nobody reviews by hand."""
    pure = PurePosixPath(path.lower())
    return (
        pure.name in _LOCKFILES
        or pure.name.endswith(_GENERATED_SUFFIXES)
        or any(part in _GENERATED_DIRS for part in pure.parts[:-1])
    )


def parse_diff(diff: str) -> tuple[FileDiff, ...]:
    """Every file in a unified diff."""
    return tuple(_parse_file(block) for block in _file_blocks(diff))


def _file_blocks(diff: str) -> Iterator[list[str]]:
    """The diff's lines, one list per file.

    Hunk bodies are consumed by the counts in their header, so a changed line
    that itself starts with ``diff --git`` never starts a new file.
    """
    block: list[str] = []
    old_left = new_left = 0
    for line in diff.split("\n"):
        if old_left > 0 or new_left > 0:
            block.append(line)
            if line.startswith("+"):
                new_left -= 1
            elif line.startswith("-"):
                old_left -= 1
            elif not line.startswith("\\"):
                old_left -= 1
                new_left -= 1
            continue
        if line.startswith("diff --git "):
            if block:
                yield block
            block = [line]
            continue
        if match := _HUNK_RE.match(line):
            old_left = int(match.group(2) or 1)
            new_left = int(match.group(4) or 1)
        if block:
            block.append(line)
    if block:
        yield block


def _strip_prefix(raw: str) -> str | None:
    """``a/x`` or ``b/x`` as ``x``; ``None`` for ``/dev/null``."""
    path = raw.split("\t", 1)[0]
    if path == "/dev/null":
        return None
    if path.startswith('"') and path.endswith('"'):
        path = path[1:-1]
    return path[2:] if path[:2] in ("a/", "b/") else path


def _paths(block: list[str]) -> tuple[str, str | None]:
    """The file's path now, and its old path when it moved."""
    old: str | None = None
    new: str | None = None
    renamed_from: str | None = None
    for line in block[1:]:
        if line.startswith("@@"):
            break
        if line.startswith("--- "):
            old = _strip_prefix(line[4:])
        elif line.startswith("+++ "):
            new = _strip_prefix(line[4:])
        elif line.startswith("rename from "):
            renamed_from = line[len("rename from ") :]
        elif line.startswith("rename to "):
            new = line[len("rename to ") :]
    path = new or old
    if path is None:
        # Mode changes and binary files carry no ---/+++ lines.
        path = block[0].rsplit(" b/", 1)[-1]
    return path, renamed_from


def _parse_file(block: list[str]) -> FileDiff:
    path, old_path = _paths(block)
    out: list[str] = [f"=== {path}" + (f" (moved from {old_path})" if old_path else "")]
    kinds: list[tuple[str, int]] = []
    commentable: set[int] = set()
    added = removed = new_line = 0
    binary = False
    in_hunk = False
    for line in block[1:]:
        if match := _HUNK_RE.match(line):
            commentable |= _near_changes(kinds)
            kinds = []
            in_hunk = True
            new_line = int(match.group(3))
            out.append(f"@@ line {new_line}{match.group(5)}")
        elif not in_hunk:
            if line.startswith(("Binary files", "GIT binary patch")):
                binary = True
                out.append("(binary file)")
            elif line.startswith(("deleted file", "new file", "old mode", "new mode")):
                out.append(line)
        elif line.startswith("+"):
            out.append(f"{new_line:>6} + {line[1:]}")
            kinds.append(("+", new_line))
            added += 1
            new_line += 1
        elif line.startswith("-"):
            out.append(f"       - {line[1:]}")
            kinds.append(("-", new_line))
            removed += 1
        elif line.startswith(" "):
            out.append(f"{new_line:>6}   {line[1:]}")
            kinds.append((" ", new_line))
            new_line += 1
    commentable |= _near_changes(kinds)
    return FileDiff(
        path=path,
        old_path=old_path,
        text="\n".join(out),
        added=added,
        removed=removed,
        commentable=frozenset(commentable),
        skipped=binary or is_generated(path),
    )


def _near_changes(kinds: Sequence[tuple[str, int]]) -> set[int]:
    """New-side lines that GitHub's own, narrower diff also shows."""
    changed = [i for i, (kind, _) in enumerate(kinds) if kind != " "]
    near: set[int] = set()
    for index in changed:
        for kind, line in kinds[max(0, index - GITHUB_CONTEXT) : index + GITHUB_CONTEXT + 1]:
            if kind != "-":
                near.add(line)
    return near


def diff_hash(files: Sequence[FileDiff]) -> str:
    """A hash of the added and removed lines only.

    Line numbers and context are left out, so rebasing or merging the base
    branch in, without touching the change itself, gives the same hash.
    """
    digest = hashlib.sha256()
    for file in sorted(files, key=lambda f: f.path):
        digest.update(f"\n{file.path}\n".encode())
        for line in file.text.split("\n"):
            if line[7:8] in ("+", "-") and not line.startswith(("===", "@@")):
                digest.update(line[7:].encode() + b"\n")
    return digest.hexdigest()


def chunk_files(files: Sequence[FileDiff]) -> tuple[str, ...]:
    """The diff text split into at most ``MAX_CHUNKS`` parts, files kept whole."""
    total = sum(f.size for f in files)
    limit = max(CHUNK_LINES, total // MAX_CHUNKS + 1)
    chunks: list[list[FileDiff]] = [[]]
    size = 0
    for file in files:
        if chunks[-1] and size + file.size > limit and len(chunks) < MAX_CHUNKS:
            chunks.append([])
            size = 0
        chunks[-1].append(file)
        size += file.size
    return tuple("\n\n".join(f.text for f in chunk) for chunk in chunks if chunk)
