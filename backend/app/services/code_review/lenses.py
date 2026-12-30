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

"""The separate reviewers a pull request goes past, and what each looks for.

Each one reads the same diff with one job. A single reviewer asked to look
for everything stops at the first few problems it meets; several with a
narrow brief each keep going within it.
"""

from dataclasses import dataclass

from app.services.code_review.types import ReviewDepth


@dataclass(frozen=True)
class Lens:
    """One reviewer's name and brief."""

    key: str
    brief: str


CORRECTNESS = Lens(
    "correctness",
    """You look for code that does the wrong thing.
Take the changed functions one at a time and run them in your head: the normal
case, then empty, null, zero, negative, duplicate, very large, out of order,
and called twice. Look for wrong conditions and off-by-one errors, missed
returns and awaits, state left half-updated when a step fails, swallowed
errors, race conditions between requests or background jobs, wrong units, time
zones and encodings, resources never released, and removed code that did
something the new code no longer does. For a bug fix, ask whether it fixes the
cause or only the reported symptom, and whether the same mistake sits next to it.""",
)
SECURITY = Lens(
    "security",
    """You are the security reviewer. Assume the caller is hostile.
Trace every value that comes from outside (request bodies, params, headers,
webhooks, file names, stored user text, model output) to where it is used.
Look for missing or wrong permission checks, access to another customer's or
user's rows (a query without its tenant filter, an id taken from the request and
never checked), SQL, shell, template, path and header injection, XSS, SSRF,
unsafe deserialisation, secrets in code, logs or responses, tokens compared or
stored badly, checks done in the browser only, races around money or
permissions, and defaults that fail open.""",
)
IMPACT = Lens(
    "impact",
    """You look at everything outside the diff that the change affects.
For each changed function, type, field, route, event, column, config key or
environment variable, find who else uses it (Grep, and code_impact when you have
it) and open those places. Report callers the change breaks or that were not
updated, API responses that no longer match their clients, migrations that lose
data, lock a big table or do not match the models, jobs or caches still holding
the old shape, behaviour that breaks while old and new versions run side by side,
queries that become slow on a large table, and code that already exists here and
was written again with a difference that matters.""",
)
REQUIREMENTS = Lens(
    "requirements",
    """You check the change against what was asked for, and its tests.
Read the ticket below (get_bud_context when you have it) and the PR description.
For each thing asked for, find the code that does it. Report what is missing,
half done, or works differently from what the ticket says, and behaviour nobody
asked for that a user would notice. Then look at the tests: report risky new
behaviour with no test, tests that would still pass if the code were wrong, and
tests that were weakened or deleted to make the change pass.""",
)

SWEEP = Lens(
    "second look",
    """Other reviewers have already been over this change. What they reported is in
the file named below. Your job is what they missed: do not repeat or rephrase it.
Start with the changed code no report mentions. Then look for problems that only
show when two parts of the change are read together, and for the failure paths:
what happens when each call in the new code fails, times out or returns nothing.""",
)

_QUICK = (CORRECTNESS, SECURITY)
_FULL = (CORRECTNESS, SECURITY, IMPACT, REQUIREMENTS)
_VERIFIERS = {ReviewDepth.QUICK: 1, ReviewDepth.STANDARD: 2, ReviewDepth.DEEP: 3}

# Verifiers get different approaches so they don't all make the same mistake.
VERIFIER_ANGLES = (
    "Try to prove each report wrong. Look for the check, caller, type or framework "
    "behaviour that already prevents it.",
    "Follow the path. Start from where the input enters and walk to the reported line, "
    "opening each file on the way. A report stands only if you can reach the failure.",
    "Compare before and after. Work out what the code did before this PR and what it does "
    "now, and whether this PR causes the problem.",
)


def lenses_for(depth: ReviewDepth) -> tuple[Lens, ...]:
    """The first-pass reviewers for a review this deep."""
    return _QUICK if depth is ReviewDepth.QUICK else _FULL


def risk_lens(depth: ReviewDepth) -> Lens:
    """The reviewer who also says how risky the change is."""
    return SECURITY if depth is ReviewDepth.QUICK else IMPACT


def verifier_count(depth: ReviewDepth) -> int:
    """How many verifiers check each report."""
    return _VERIFIERS[depth]


def sweeps(depth: ReviewDepth, round_number: int) -> bool:
    """Whether to look again for what the first pass missed."""
    return depth is ReviewDepth.DEEP and round_number == 1
