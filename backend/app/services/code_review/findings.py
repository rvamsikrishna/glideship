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

"""Reads findings out of agents' answers, and tells when two are the same."""

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Any, Protocol

from app.models.pr_review_finding import FindingSeverity
from app.services.code_review.types import CATEGORIES, Finding, ReviewWorkspace

_NEAR_LINES = 5
_WORD_RE = re.compile(r"[a-z0-9_]{3,}")
_STOPWORDS = frozenset(
    {
        *("the", "and", "for", "not", "are", "was", "with", "that", "this", "from", "when"),
        *("can", "could", "should", "will", "has", "have", "into", "its", "does", "but"),
        *("may", "never", "always", "missing", "wrong"),
    }
)
SEVERITY_ORDER = {
    FindingSeverity.IMPORTANT: 0,
    FindingSeverity.NIT: 1,
    FindingSeverity.PRE_EXISTING: 2,
}


class Located(Protocol):
    """Anything with a place in the code and a title."""

    @property
    def file(self) -> str: ...
    @property
    def line(self) -> int | None: ...
    @property
    def category(self) -> str: ...
    @property
    def title(self) -> str: ...


def parse_findings(answer: dict[str, Any], lens: str, workspace: ReviewWorkspace) -> list[Finding]:
    """The usable findings in one reviewer's answer; malformed entries are dropped."""
    found: list[Finding] = []
    for raw in answer.get("findings") or []:
        if isinstance(raw, dict) and (finding := _parse_one(raw, lens, workspace)):
            found.append(finding)
    return found


def _parse_one(raw: dict[str, Any], lens: str, workspace: ReviewWorkspace) -> Finding | None:
    title = _text(raw.get("title"), 200).replace("\n", " ")
    body = _text(raw.get("body"), 3000)
    path = _text(raw.get("file"), 1000).removeprefix("./")
    if not title or not body or not path:
        return None
    # A report about a file that doesn't exist wasn't read from the code.
    if workspace.file(path) is None and not _exists(workspace, path):
        return None
    category = _text(raw.get("category"), 40)
    return Finding(
        file=path,
        line=_line(raw.get("line")),
        severity=parse_severity(raw.get("severity")) or FindingSeverity.NIT,
        category=category if category in CATEGORIES else "other",
        title=title,
        body=body,
        evidence=_text(raw.get("evidence"), 1500),
        lenses=(lens,),
    )


def _exists(workspace: ReviewWorkspace, path: str) -> bool:
    try:
        file = (workspace.path / path).resolve()
        return file.is_relative_to(workspace.path.resolve()) and file.is_file()
    except (OSError, ValueError):
        return False


def _text(raw: object, limit: int) -> str:
    if isinstance(raw, list):
        raw = "; ".join(str(part) for part in raw)
    return raw.replace("\x00", "").strip()[:limit] if isinstance(raw, str) else ""


def _line(raw: object) -> int | None:
    if isinstance(raw, str) and (match := re.match(r"\s*(\d+)", raw)):
        raw = int(match.group(1))
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 < raw < 10_000_000:
        return None
    return raw


def parse_severity(raw: object) -> FindingSeverity | None:
    """The severity an agent named, if it's one of ours."""
    try:
        return FindingSeverity(str(raw).strip().lower().replace("-", "_"))
    except ValueError:
        return None


def fingerprint(finding: Located) -> str:
    """A stable id for a finding, independent of its line."""
    words = " ".join(sorted(_words(finding.title)))
    return hashlib.sha256(f"{finding.file}|{finding.category}|{words}".encode()).hexdigest()


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower())) - _STOPWORDS


def _overlap(a: str, b: str) -> float:
    left, right = _words(a), _words(b)
    return len(left & right) / min(len(left), len(right)) if left and right else 0.0


def same_problem(a: Located, b: Located) -> bool:
    """Whether two findings describe the same problem.

    Agents word the same thing differently, so the place counts most: on (or
    next to) the same line a loose match is enough, further apart in the file
    the titles have to agree.
    """
    if a.file != b.file:
        return False
    overlap = _overlap(a.title, b.title)
    if a.line is None or b.line is None:
        return overlap >= 0.6
    distance = abs(a.line - b.line)
    if distance <= _NEAR_LINES:
        return overlap >= 0.34 or (distance <= 1 and a.category == b.category)
    return overlap >= 0.75


def merge_duplicates(findings: Iterable[Finding]) -> list[Finding]:
    """One entry per problem, keeping the best-described one and who reported it."""
    merged: list[Finding] = []
    for finding in findings:
        for index, other in enumerate(merged):
            if same_problem(finding, other):
                merged[index] = _combine(other, finding)
                break
        else:
            merged.append(finding)
    return merged


def _combine(a: Finding, b: Finding) -> Finding:
    ranked = sorted((a, b), key=lambda f: (SEVERITY_ORDER[f.severity], -len(f.evidence)))
    lenses = tuple(dict.fromkeys((*a.lenses, *b.lenses)))
    return replace(ranked[0], lenses=lenses)


def without_known(findings: Iterable[Finding], known: Sequence[Located]) -> list[Finding]:
    """Findings nobody has raised on this PR before."""
    return [f for f in findings if not any(same_problem(f, k) for k in known)]


def rank(findings: Iterable[Finding]) -> list[Finding]:
    """Most serious and most agreed-on first."""
    return sorted(
        findings,
        key=lambda f: (
            SEVERITY_ORDER[f.severity],
            -f.agreement,
            -len(f.lenses),
            f.file,
            f.line or 0,
        ),
    )


def hold_back(
    findings: Sequence[Finding], *, max_nits: int, max_total: int
) -> tuple[list[Finding], int]:
    """What to post, and how many smaller findings were left out.

    Important findings are never held back: ``max_total`` only limits the rest.
    """
    important = [f for f in findings if f.severity is FindingSeverity.IMPORTANT]
    room = max(0, max_total - len(important))
    nits = [f for f in findings if f.severity is FindingSeverity.NIT][:max_nits]
    older = [f for f in findings if f.severity is FindingSeverity.PRE_EXISTING][:max_nits]
    kept = important + (nits + older)[:room]
    return kept, len(findings) - len(kept)
