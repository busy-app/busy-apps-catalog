"""GitHub API adapter for publishing trusted catalog reports."""

import json
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Protocol

from tools.lib_http import HttpError, Reply, request

# `.` and `..` are not names: the client would resolve them into another API path.
REPOSITORY = re.compile(r"^(?!\.\.?/)[A-Za-z0-9_.-]+/(?!\.\.?$)[A-Za-z0-9_.-]+$")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
MAX_RESPONSE = 16 * 1024 * 1024


class GitHubError(RuntimeError):
    """The API answered with an error status (`status`) or not at all (`status` is None)."""

    def __init__(self, status: int | None) -> None:
        """Keep the status; the message never holds the URL, token or body."""
        super().__init__(
            "GitHub API is unreachable"
            if status is None
            else f"GitHub API returned HTTP {status}"
        )
        self.status = status


class GitHubGateway:
    """Read pull-request state and write bot reports through GitHub's REST API."""

    def __init__(self, repository: str, token: str) -> None:
        """
        Store the repository and access token for requests to api.github.com.

        Repository validation prevents URLs or paths from redirecting credentials.
        """
        if not REPOSITORY.fullmatch(repository) or not token:
            raise ValueError("Invalid GitHub repository or token")
        self._repository = repository
        self._token = token

    def owner_login(self) -> str:
        """`owner.login` of this repository, with the capitalization GitHub uses."""
        owner = self.repository().get("owner")
        login = owner.get("login") if isinstance(owner, dict) else None
        if not isinstance(login, str) or not login:
            raise ValueError("GitHub returned no repository owner")
        return login

    def repository(self) -> dict:
        """This repository as the API returns it: `owner` (`id`, `login`, `type`), `fork`."""
        data = self._request("GET", "")
        if not isinstance(data, dict):
            raise ValueError("GitHub returned no repository")
        return data

    def can_be_assigned(self, login: str) -> bool:
        """
        Whether GitHub lets `login` be assigned to issues here: 204 is yes, 404 is no.

        Any other answer, a 200 included, raises `GitHubError`: the API documents only
        these two, so nothing else is read as write access. In a repository of a user
        account only the owner and the collaborators can be assigned, and every
        collaborator there has write access. In a repository of an organization a member
        with read access can be assigned too. The login is compared as written, so it
        must come from GitHub (the PR author), not from a person.
        """
        if not LOGIN.fullmatch(login):
            return False
        status = self._send("GET", f"assignees/{login}", accept=(404,)).status
        if status == 204:
            return True
        if status == 404:
            return False
        raise GitHubError(status)

    def _request(
        self, method: str, path: str, body: Mapping[str, object] | None = None
    ) -> object:
        """Call a fixed GitHub API path and parse the JSON response."""
        return json.loads(self._send(method, path, body).content)

    def _send(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        accept: Collection[int] = (),
    ) -> Reply:
        """
        Call a fixed GitHub API path and return the 2xx answer, or one of `accept`.

        Idempotent requests are retried by `lib_http` (5xx, 429, network errors).
        Errors expose the status code only and never include the token or response body.
        """
        try:
            return request(
                method,
                f"https://api.github.com/repos/{self._repository}"
                + (f"/{path}" if path else ""),
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {self._token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json=body,
                max_bytes=MAX_RESPONSE,
                accept=accept,
                # A renamed or moved repository answers 301 to /repositories/<id>.
                follow_to="https://api.github.com/",
            )
        except HttpError as error:
            raise GitHubError(error.status) from None

    def collaborator_permission(self, login: str) -> str:
        """
        The repository permission of a user: admin, maintain, write, triage, read or none.

        A user who is not a collaborator, or a login that cannot be one, is `none`.
        """
        if not LOGIN.fullmatch(login):
            return "none"
        try:
            data = self._request("GET", f"collaborators/{login}/permission")
        except RuntimeError as error:
            if "HTTP 404" in str(error):
                return "none"
            raise
        value = data.get("permission") if isinstance(data, dict) else None
        return value if isinstance(value, str) else "none"

    def pull_head(self, number: int) -> str:
        """
        Read the current commit at the head of the pull request.

        An unexpected API response fails the report rather than assuming a SHA.
        """
        result = self._request("GET", f"pulls/{number}")
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("head"), dict)
            or not isinstance(result["head"].get("sha"), str)
        ):
            raise TypeError("Invalid pull request response")
        return result["head"]["sha"]

    def comments(self, number: int) -> Sequence[Mapping[str, object]]:
        """
        Read every page of comments for the requested pull request.

        A bounded page count prevents an unbounded reporting job.
        """
        result = []
        for page in range(1, 101):
            response = self._request(
                "GET", f"issues/{number}/comments?per_page=100&page={page}"
            )
            if not isinstance(response, list) or any(
                not isinstance(item, dict) for item in response
            ):
                raise ValueError("Invalid comment response")
            result.extend(response)
            if len(response) < 100:
                return result
        raise ValueError("Too many comment pages")

    def create_comment(self, number: int, body: str) -> None:
        """
        Create the first catalog checks comment on the pull request.

        The caller provides already escaped report text.
        """
        self._request("POST", f"issues/{number}/comments", {"body": body})

    def update_comment(self, comment_id: int, body: str) -> None:
        """
        Replace the body of an existing bot-owned comment.

        Ownership is verified by the calling report service.
        """
        self._request("PATCH", f"issues/comments/{comment_id}", {"body": body})

    def create_check(
        self,
        sha: str,
        conclusion: str,
        summary: str,
        annotations: Sequence[Mapping[str, object]] = (),
    ) -> None:
        """
        Publish the catalog-checks check run for the reviewed commit.

        The workflow token requires checks:write permission. GitHub accepts at most
        50 annotations per request, so the list is cut to that.
        """
        self._request(
            "POST",
            "check-runs",
            {
                "name": "catalog-checks",
                "head_sha": sha,
                "status": "completed",
                "conclusion": conclusion,
                "output": {
                    "title": "Catalog checks",
                    "summary": summary,
                    "annotations": list(annotations[:50]),
                },
            },
        )


class _Requester(Protocol):
    """Anything that can GET a fixed repository API path."""

    def _request(
        self, method: str, path: str, body: Mapping[str, object] | None = None
    ) -> object:
        """GET a fixed repository API path and parse the JSON answer."""


def paged(gateway: _Requester, path: str, key: str | None = None) -> list[dict]:
    """
    Read all bounded pages of one fixed GitHub API collection.

    Malformed or excessively large collections fail closed.
    """
    items = []
    for page in range(1, 101):
        separator = "&" if "?" in path else "?"
        response = gateway._request("GET", f"{path}{separator}per_page=100&page={page}")
        batch = response.get(key) if key and isinstance(response, dict) else response
        if not isinstance(batch, list) or any(
            not isinstance(item, dict) for item in batch
        ):
            raise ValueError("Invalid GitHub collection")
        items.extend(batch)
        if len(batch) < 100:
            return items
    raise ValueError("GitHub collection exceeds page limit")
