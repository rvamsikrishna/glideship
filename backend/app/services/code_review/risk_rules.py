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

"""How risky a change is, judged from the files it touches (no I/O).

High is where a mistake is expensive or hard to undo: payments, sign-in and
permissions, database migrations, deleted data, secrets, and how the product
is built and deployed. Docs, wording and tests alone are low. Everything else
is medium. A very large change goes up one level.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from app.services.code_review.types import FileDiff


class RiskLevel(StrEnum):
    """How bad it is if the change is wrong."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def order(self) -> int:
        """Higher for more risk, to compare levels."""
        return list(RiskLevel).index(self)


@dataclass(frozen=True)
class RiskReason:
    """One thing that sets the level, and the files behind it."""

    key: str
    level: RiskLevel
    text: str
    files: tuple[str, ...] = ()


LARGE_CHANGE_LINES = 1000

_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_MONEY = frozenset(
    {
        *("payment", "payments", "payout", "payouts", "billing", "invoice", "invoices"),
        *("refund", "refunds", "stripe", "paypal", "ledger", "wallet", "payroll"),
        *("subscription", "subscriptions", "pricing", "settlement", "settlements"),
    }
)
_ACCESS = frozenset(
    {
        *("auth", "authentication", "authorization", "authorisation", "login", "signin"),
        *("oauth", "sso", "saml", "jwt", "permission", "permissions", "rbac", "acl"),
        *("password", "passwords", "security", "mfa", "impersonation"),
    }
)
_SECRETS = frozenset(
    {"secret", "secrets", "credential", "credentials", "encryption", "crypto", "vault", "keystore"}
)
_MIGRATIONS = frozenset({"migration", "migrations", "alembic", "flyway", "liquibase"})
_DEPLOY_DIRS = frozenset(
    {"terraform", "k8s", "kubernetes", "helm", "ansible", "deploy", "deployment", ".circleci"}
)
_DEPLOY_NAMES = frozenset(
    {
        *("jenkinsfile", "procfile", "fly.toml", "render.yaml", "vercel.json", "netlify.toml"),
        *(".gitlab-ci.yml", "azure-pipelines.yml", "bitbucket-pipelines.yml", "app.yaml"),
        *("cloudbuild.yaml", "buildspec.yml", "nginx.conf"),
    }
)
_DOC_SUFFIXES = (".md", ".mdx", ".rst", ".adoc", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
_DOC_NAMES = frozenset({"license", "notice", "authors", "codeowners.md", "changelog"})
_WORDING_DIRS = frozenset({"locales", "locale", "i18n", "translations", "lang"})
_WORDING_SUFFIXES = (".json", ".po", ".pot", ".yml", ".yaml", ".arb", ".strings", ".properties")
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs", "e2e", "fixtures"})
_TEST_NAME_RE = re.compile(
    r"(^test_|_test\.|\.test\.|\.spec\.|_spec\.|^conftest\.py$|Tests?\.\w+$)"
)
_DELETES_RE = re.compile(
    r"\b(DROP\s+(TABLE|COLUMN|SCHEMA|DATABASE)|TRUNCATE\s+TABLE|DELETE\s+FROM)\b"
    r"|\b(drop_table|drop_column|dropTable|dropColumn|deleteMany|delete_many|destroy_all"
    r"|delete_all)\b",
    re.IGNORECASE,
)


def assess(files: Sequence[FileDiff], extra_paths: Iterable[str] = ()) -> list[RiskReason]:
    """Every reason behind the change's level. The highest one sets it."""
    shown = [f for f in files if not f.skipped]
    paths = list(dict.fromkeys(p for f in shown for p in (f.path, f.old_path) if p))
    # The team's own paths count even for tests and docs.
    extra = tuple(p for p in paths if _under(p, extra_paths))
    code = [p for p in paths if not is_harmless(p)]
    reasons = [
        RiskReason(key, RiskLevel.HIGH, text, hits)
        for key, text, matches in _RULES
        if (hits := tuple(p for p in code if matches(p)))
    ]
    if extra:
        text = "Changes a path your team marked as high risk"
        reasons.insert(0, RiskReason("team_path", RiskLevel.HIGH, text, extra))
    if deletes := tuple(f.path for f in shown if not is_harmless(f.path) and _deletes_data(f)):
        reasons.append(RiskReason("deletes", RiskLevel.HIGH, "Deletes stored data", deletes))
    if reasons:
        return reasons
    if paths and not code:
        base = RiskReason("harmless", RiskLevel.LOW, "Only docs, wording or tests change")
    else:
        base = RiskReason("ordinary", RiskLevel.MEDIUM, "An ordinary change")
    lines = sum(f.added + f.removed for f in shown)
    if lines < LARGE_CHANGE_LINES:
        return [base]
    raised = RiskLevel.MEDIUM if base.level is RiskLevel.LOW else RiskLevel.HIGH
    return [base, RiskReason("size", raised, f"Very large: {lines} changed lines")]


def is_harmless(path: str) -> bool:
    """Docs, wording and tests: nothing a customer runs."""
    pure = PurePosixPath(path)
    name = pure.name.lower()
    folders = {part.lower() for part in pure.parts[:-1]}
    return (
        name.endswith(_DOC_SUFFIXES)
        or name.removesuffix(".txt") in _DOC_NAMES
        or bool(folders & _TEST_DIRS)
        or _TEST_NAME_RE.search(pure.name) is not None
        or (bool(folders & _WORDING_DIRS) and name.endswith(_WORDING_SUFFIXES))
    )


def _words(path: str) -> set[str]:
    """The words of a path: ``src/RefundService.ts`` holds "refund" and "service"."""
    return {word.lower() for word in _WORD_RE.findall(path)}


def _names(words: frozenset[str]) -> Callable[[str], bool]:
    return lambda path: bool(_words(path) & words)


def _is_migration(path: str) -> bool:
    folders = set(PurePosixPath(path.lower()).parts[:-1])
    return bool(folders & _MIGRATIONS) or path.lower().endswith((".sql", ".prisma"))


def _is_secret(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return (
        name == ".env"
        or name.startswith(".env.")
        or name.endswith((".pem", ".key", ".p12", ".jks"))
        or bool(_words(path) & _SECRETS)
    )


def _is_deployment(path: str) -> bool:
    pure = PurePosixPath(path.lower())
    return (
        path.lower().startswith((".github/workflows/", ".github/actions/"))
        or pure.name in _DEPLOY_NAMES
        or pure.name.startswith(("dockerfile", "docker-compose", "compose.y"))
        or pure.name.endswith((".dockerfile", ".tf", ".tfvars"))
        or bool(_DEPLOY_DIRS.intersection(pure.parts[:-1]))
    )


_RULES: tuple[tuple[str, str, Callable[[str], bool]], ...] = (
    ("money", "Changes how money is handled", _names(_MONEY)),
    ("access", "Changes sign-in or permissions", _names(_ACCESS)),
    ("migration", "Changes the database structure", _is_migration),
    ("secrets", "Changes how secrets are handled", _is_secret),
    ("deployment", "Changes how the product is built or deployed", _is_deployment),
)


def _deletes_data(file: FileDiff) -> bool:
    """Whether an added line removes stored data. Added lines read ``   12 + text``."""
    return any(
        line[7:8] == "+" and _DELETES_RE.search(line[8:]) is not None
        for line in file.text.split("\n")
    )


def _under(path: str, patterns: Iterable[str]) -> bool:
    """Whether ``path`` is one of the listed files, folders or ``*`` patterns."""
    for pattern in patterns:
        clean = pattern.strip().strip("/")
        if not clean:
            continue
        if "*" in clean:
            if fnmatchcase(path, clean):
                return True
        elif path == clean or path.startswith(f"{clean}/"):
            return True
    return False
