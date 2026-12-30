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

"""Picks which part of a repository to read next (no I/O).

Files are taken in path order starting at the one read longest ago, so a night
covers neighbouring files and every file has its turn before any has a second.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import PurePosixPath

from app.services.code_review.checkout import is_agent_config
from app.services.code_review.patch import is_generated
from app.services.code_review.risk_rules import is_harmless

MAX_FILES = 25
MAX_BYTES = 150_000
# Bigger than this is data or generated code, whatever its name says.
_MAX_FILE_BYTES = 300_000
_CODE_SUFFIXES = frozenset(
    {
        *(".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte"),
        *(".java", ".kt", ".kts", ".scala", ".groovy", ".go", ".rs", ".rb", ".php"),
        *(".cs", ".fs", ".vb", ".razor", ".swift", ".m", ".mm", ".dart", ".c", ".h"),
        *(".cc", ".cpp", ".hpp", ".ex", ".exs", ".erl", ".clj", ".lua", ".pl"),
        *(".sh", ".ps1", ".sql"),
    }
)


@dataclass(frozen=True)
class SourceFile:
    """A file in the repository and its size in bytes."""

    path: str
    size: int


@dataclass(frozen=True)
class Area:
    """The files one night reads, and the folder they share."""

    name: str
    files: tuple[str, ...]


def is_reviewable(file: SourceFile) -> bool:
    """Whether a file is code people wrote that customers run."""
    return (
        PurePosixPath(file.path.lower()).suffix in _CODE_SUFFIXES
        and 0 < file.size <= _MAX_FILE_BYTES
        and not is_generated(file.path)
        and not is_harmless(file.path)
        and not is_agent_config(file.path)
    )


def pick_area(files: Sequence[SourceFile], last_read: Mapping[str, date]) -> Area | None:
    """The next files to read; ``None`` when the repository has no code to review."""
    code = sorted((f for f in files if is_reviewable(f)), key=lambda f: _place(f.path))
    if not code:
        return None

    def age(file: SourceFile) -> date:
        return last_read.get(file.path, date.min)

    oldest = min(age(f) for f in code)
    start = next(i for i, f in enumerate(code) if age(f) == oldest)
    picked: list[SourceFile] = []
    size = 0
    for file in code[start:]:
        full = len(picked) >= MAX_FILES or size + file.size > MAX_BYTES
        if picked and (full or age(file) != oldest):
            break
        picked.append(file)
        size += file.size
    paths = tuple(f.path for f in picked)
    return Area(name=_shared_folder(paths), files=paths)


def _place(path: str) -> tuple[str, str]:
    """Sorts a folder's own files together, before those of its subfolders."""
    pure = PurePosixPath(path)
    return str(pure.parent), pure.name


def _shared_folder(paths: Sequence[str]) -> str:
    """The deepest folder all of ``paths`` are in."""
    shared: list[str] = []
    for parts in zip(*(PurePosixPath(p).parts[:-1] for p in paths), strict=False):
        if len(set(parts)) != 1:
            break
        shared.append(parts[0])
    return "/".join(shared) or "the top folder"
