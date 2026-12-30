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

"""Independent verifiers vote on every report; only what most confirm is posted."""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from app.models.pr_review_finding import FindingSeverity
from app.services.code_review.agents import AgentPool, gather_named
from app.services.code_review.findings import SEVERITY_ORDER, parse_severity
from app.services.code_review.lenses import VERIFIER_ANGLES
from app.services.code_review.prompts import follow_up_prompt, verifier_prompt
from app.services.code_review.types import (
    Finding,
    KnownFinding,
    ReviewError,
    ReviewStats,
    ReviewWorkspace,
)
from app.services.code_review.workspace import write_material

BATCH = 12


@dataclass(frozen=True)
class Vote:
    """One verifier's decision on one report."""

    verdict: str
    severity: FindingSeverity | None = None
    caused_here: bool = True


async def verify_findings(
    pool: AgentPool,
    workspace: ReviewWorkspace,
    brief: str,
    candidates: Sequence[Finding],
    *,
    verifiers: int,
    stats: ReviewStats,
    prompt: Callable[[str, str, str], str] = verifier_prompt,
) -> list[Finding]:
    """The candidates that most verifiers confirmed, with the severity they agreed on.

    ``prompt`` words the verifier's job, given its angle, the brief and the reports' path.

    Raises :class:`ReviewError` when a batch got no answer at all: posting
    unchecked reports, or quietly dropping them, would both be wrong.
    """
    prompts: list[tuple[str, str]] = []
    batches = [list(candidates[i : i + BATCH]) for i in range(0, len(candidates), BATCH)]
    for number, batch in enumerate(batches):
        path = write_material(workspace, f"reports-{number + 1}.txt", _describe(batch))
        for voter in range(verifiers):
            angle = VERIFIER_ANGLES[voter % len(VERIFIER_ANGLES)]
            prompts.append((f"verify:{number}:{voter}", prompt(angle, brief, path)))
    answers = await gather_named(pool, prompts, expect="verdicts")
    stats.verifiers = verifiers
    stats.failed_verifiers = sum(1 for answer in answers.values() if answer is None)

    confirmed: list[Finding] = []
    for number, batch in enumerate(batches):
        ballots = [
            _ballot(answer)
            for voter in range(verifiers)
            if (answer := answers[f"verify:{number}:{voter}"]) is not None
        ]
        if not ballots:
            raise ReviewError(pool.last_error or "The reported problems could not be checked")
        for index, finding in enumerate(batch, start=1):
            votes = [ballot.get(f"F{index}", Vote("unsure")) for ballot in ballots]
            if (settled := settle(finding, votes)) is not None:
                confirmed.append(settled)
    stats.rejected = len(candidates) - len(confirmed)
    return confirmed


def settle(finding: Finding, votes: Sequence[Vote]) -> Finding | None:
    """The finding with its agreed severity, or ``None`` when most didn't confirm it."""
    agreed = [vote for vote in votes if vote.verdict == "confirmed"]
    if len(agreed) * 2 <= len(votes):
        return None
    severities = [vote.severity or finding.severity for vote in agreed]
    counts = Counter(severities)
    # Most votes win; on a tie the more serious one does.
    severity = min(counts, key=lambda s: (-counts[s], SEVERITY_ORDER[s]))
    if sum(not vote.caused_here for vote in agreed) * 2 > len(agreed):
        severity = FindingSeverity.PRE_EXISTING
    return replace(finding, severity=severity, agreement=len(agreed) / len(votes))


def _ballot(answer: dict[str, Any]) -> dict[str, Vote]:
    ballot: dict[str, Vote] = {}
    for raw in answer.get("verdicts") or []:
        if isinstance(raw, dict):
            ballot[str(raw.get("id", "")).strip().upper()] = Vote(
                verdict=str(raw.get("verdict", "")).strip().lower(),
                severity=parse_severity(raw.get("severity")),
                caused_here=raw.get("caused_by_this_pr") is not False,
            )
    return ballot


def _describe(findings: Sequence[Finding | KnownFinding]) -> str:
    """Reports as plain text, numbered F1, F2 and so on."""
    blocks: list[str] = []
    for index, finding in enumerate(findings, start=1):
        place = f"{finding.file}:{finding.line}" if finding.line else finding.file
        block = f"F{index}  {place}  [{finding.category}]\n{finding.title}\n{finding.body}"
        if isinstance(finding, Finding) and finding.evidence:
            block += f"\nEvidence given: {finding.evidence}"
        blocks.append(block)
    return "\n\n---\n\n".join(blocks)


def describe_reports(findings: Sequence[Finding]) -> str:
    """Reports as text for the second-look reviewer."""
    return _describe(findings) or "(the other reviewers reported nothing)"


async def find_fixed(
    pool: AgentPool,
    workspace: ReviewWorkspace,
    brief: str,
    earlier: Sequence[KnownFinding],
) -> tuple[KnownFinding, ...]:
    """Which open findings from earlier rounds the current code has fixed.

    A failure here only means nothing is marked fixed, so it isn't raised.
    """
    if not earlier:
        return ()
    path = write_material(workspace, "earlier-findings.txt", _describe(earlier))
    answer = await pool.ask("follow-up", follow_up_prompt(brief, path), expect="verdicts")
    ballot = _ballot(answer) if answer else {}
    return tuple(
        finding
        for index, finding in enumerate(earlier, start=1)
        if (vote := ballot.get(f"F{index}")) is not None and vote.verdict == "fixed"
    )
