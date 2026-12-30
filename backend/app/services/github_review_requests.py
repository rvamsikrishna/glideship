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

"""GitHub calls around a review: asking a person, and answering and resolving threads."""

from typing import Any

import structlog
from httpx import AsyncClient, HTTPError

logger = structlog.get_logger(__name__)

_API = "https://api.github.com"
_MAX_THREAD_PAGES = 5
_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved comments(first: 1) { nodes { databaseId } } }
      }
    }
  }
}"""
_RESOLVE_MUTATION = """
mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id } } }"""


class GitHubReviewRequests:
    """Reviewer requests and thread resolution for one installation token.

    Both are extras on top of a review that is already posted, so a refusal
    from GitHub is logged and reported as ``False`` / 0, never raised.
    """

    def __init__(self, token: str) -> None:
        self._headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def request_reviewer(self, owner_repo: str, pr_number: int, login: str) -> bool:
        """Ask ``login`` to review the pull request."""
        url = f"{_API}/repos/{owner_repo}/pulls/{pr_number}/requested_reviewers"
        return await self._post(url, {"reviewers": [login]}, "request_reviewer") is not None

    async def reply(self, owner_repo: str, pr_number: int, comment_id: int, body: str) -> bool:
        """Answer in the conversation that ``comment_id`` started."""
        url = f"{_API}/repos/{owner_repo}/pulls/{pr_number}/comments/{comment_id}/replies"
        return await self._post(url, {"body": body}, "reply") is not None

    async def resolve_threads(self, owner_repo: str, pr_number: int, comment_ids: set[int]) -> int:
        """Resolve the open threads started by ``comment_ids``; returns how many were."""
        if not comment_ids:
            return 0
        resolved = 0
        for thread_id in await self._open_threads(owner_repo, pr_number, comment_ids):
            if await self._graphql(_RESOLVE_MUTATION, {"id": thread_id}) is not None:
                resolved += 1
        return resolved

    async def _open_threads(
        self, owner_repo: str, pr_number: int, comment_ids: set[int]
    ) -> list[str]:
        owner, _, name = owner_repo.partition("/")
        found: list[str] = []
        after: str | None = None
        for _page in range(_MAX_THREAD_PAGES):
            data = await self._graphql(
                _THREADS_QUERY,
                {"owner": owner, "name": name, "number": pr_number, "after": after},
            )
            pull = ((data or {}).get("repository") or {}).get("pullRequest") or {}
            threads = pull.get("reviewThreads") or {}
            for node in threads.get("nodes") or []:
                first = ((node.get("comments") or {}).get("nodes") or [{}])[0]
                if not node.get("isResolved") and first.get("databaseId") in comment_ids:
                    found.append(node["id"])
            info = threads.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
        return found

    async def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any] | None:
        body = {"query": query, "variables": variables}
        answer = await self._post(f"{_API}/graphql", body, "graphql")
        if answer is None:
            return None
        if answer.get("errors"):
            # GraphQL reports refusals with a 200.
            logger.warning("github_graphql_errors", count=len(answer["errors"]))
            return None
        data = answer.get("data")
        return data if isinstance(data, dict) else None

    async def _post(self, url: str, body: dict[str, Any], what: str) -> dict[str, Any] | None:
        try:
            async with AsyncClient(timeout=30) as client:
                resp = await client.post(url, json=body, headers=self._headers)
                resp.raise_for_status()
                answer = resp.json()
        except (HTTPError, ValueError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning("github_review_call_failed", call=what, status=status)
            return None
        return answer if isinstance(answer, dict) else None
