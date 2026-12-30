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

"""The text of a posted review, written for the author of the pull request."""

import re
from collections.abc import Sequence

from app.models.pr_review_finding import FindingSeverity
from app.services.code_review.types import Finding, ReviewOutcome, ReviewWorkspace

# Invisible on GitHub. Marks our own posts, so the webhook that echoes them
# back is recognised even when it arrives before the review id is stored.
MARKER = "<!-- glideship-review -->"
STEP_BACK_AFTER = 3
_BODY_LIMIT = 60_000

_BADGES = {
    FindingSeverity.IMPORTANT: "🔴 **Important**",
    FindingSeverity.NIT: "🟡 **Minor**",
    FindingSeverity.PRE_EXISTING: "🟣 **Already there before this PR**",
}
_CODE_RE = re.compile(r"(```.*?```|`[^`\n]*`)", re.DOTALL)
_MENTION_RE = re.compile(r"(?<![\w/])@(?=\w)")
_SECRET_RES = (
    re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}"),
    re.compile(r"x-access-token:[^@\s]+"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bA(?:KIA|SIA)[A-Z0-9]{16}\b"),
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
    ),
)


def safe_text(text: str) -> str:
    """Agent text made safe to post in public.

    Secrets a reviewer came across are blanked, HTML comments (which could fake
    our marker) are broken up, and ``@name`` in prose no longer pings anyone.
    """
    for pattern in _SECRET_RES:
        text = pattern.sub("[secret removed]", text)
    text = text.replace("<!--", "<!\u200b--")
    parts = _CODE_RE.split(text)
    return "".join(
        part if index % 2 else _MENTION_RE.sub("@\u200b", part) for index, part in enumerate(parts)
    )


def finding_comment(finding: Finding) -> str:
    """One inline comment."""
    title = safe_text(finding.title)
    return f"{_BADGES[finding.severity]}: {title}\n\n{safe_text(finding.body)}\n\n{MARKER}"


def split_inline(
    findings: Sequence[Finding], workspace: ReviewWorkspace
) -> tuple[list[Finding], list[Finding]]:
    """Findings GitHub can show on their line, and the ones that go in the summary."""
    inline: list[Finding] = []
    rest: list[Finding] = []
    for finding in findings:
        file = workspace.file(finding.file)
        fits = file is not None and finding.line in file.commentable
        (inline if fits else rest).append(finding)
    return inline, rest


def summary(
    outcome: ReviewOutcome,
    in_summary: Sequence[Finding],
    still_open: int,
    risk: tuple[str, str | None] | None = None,
) -> str:
    """The review's main comment. Always says something, also when all is well.

    ``risk`` is the change's level and why it has it.
    """
    parts = ["### Automated review", _headline(outcome, still_open)]
    if risk is not None:
        level, why = risk
        parts.append(f"**Risk: {level}.**" + (f" {safe_text(why)}." if why else ""))
    if any(f.severity is FindingSeverity.IMPORTANT for f in outcome.findings):
        parts.append(
            "Each 🔴 problem has to be fixed before this goes to testing. If one isn't worth "
            "fixing, reply with the reason and resolve the conversation."
        )
    if outcome.stats.partial:
        names = ", ".join(outcome.stats.failed_reviewers)
        parts.append(f"⚠️ Part of this review did not run ({names}), so look closer there.")
    if outcome.stats.held_back_nits:
        count = outcome.stats.held_back_nits
        parts.append(f"{count} smaller {_plural(count, 'point')} left out.")
    if in_summary:
        parts.append("**On lines this PR does not show:**")
        parts.extend(_summary_item(f) for f in in_summary)
    if outcome.round > STEP_BACK_AFTER and any(
        f.severity is FindingSeverity.IMPORTANT for f in outcome.findings
    ):
        parts.append(
            f"This is review round {outcome.round} and new problems are still turning up. It may "
            "be quicker to step back and talk the approach through with the reviewer."
        )
    parts.append("An automated review can miss things. A person reviews this next.")
    return "\n\n".join(parts)[:_BODY_LIMIT] + f"\n\n{MARKER}"


def _summary_item(finding: Finding) -> str:
    """A finding as a list item, for one that has no line in the diff."""
    place = f"{finding.file}:{finding.line}" if finding.line else finding.file
    body = safe_text(finding.body).replace("\n", "\n  ")
    return f"- {_BADGES[finding.severity]} `{place}`: {safe_text(finding.title)}\n\n  {body}"


def _headline(outcome: ReviewOutcome, still_open: int) -> str:
    important = sum(f.severity is FindingSeverity.IMPORTANT for f in outcome.findings)
    minor = len(outcome.findings) - important
    if not outcome.stats.reviewers:
        text = "Only generated or binary files changed, so there was nothing to review."
    elif important:
        text = f"{important} {_plural(important, 'problem')} to fix before merging"
        text += f", and {minor} smaller {_plural(minor, 'point')}." if minor else "."
    elif minor:
        text = f"Nothing that should hold up the merge. {minor} smaller {_plural(minor, 'point')}."
    elif outcome.round > 1 or still_open:
        text = "No new problems found."
    else:
        text = "No problems found."
    if outcome.fixed:
        text += f" {len(outcome.fixed)} earlier {_plural(len(outcome.fixed), 'finding')} fixed."
    if still_open:
        text += f" {still_open} earlier {_plural(still_open, 'finding')} still open."
    return text


def _plural(count: int, word: str) -> str:
    return word if count == 1 else f"{word}s"
