"""Tests for the GitHub report adapter without network access."""

from unittest.mock import patch

import httpx2
import pytest

from tools.lib_github import GitHubError, GitHubGateway, paged


def test_comment_pagination_and_check() -> None:
    """
    Read all comment pages and construct a check run for the reviewed SHA.

    A fake request transport prevents real GitHub writes.
    """
    gateway = GitHubGateway("owner/repository", "fake")
    with patch.object(
        gateway,
        "_request",
        side_effect=[[{"id": i} for i in range(100)], [{"id": 101}], {}],
    ) as request:
        assert len(gateway.comments(5)) == 101
        gateway.create_check("a" * 40, "success", "Done")
    assert "page=2" in request.call_args_list[1].args[1]
    assert request.call_args_list[2].args[2]["name"] == "catalog-checks"


def test_reject_repo_url() -> None:
    """
    Reject repository strings that could change the GitHub API destination.

    Tokens must never be sent to an arbitrary endpoint.
    """
    with pytest.raises(ValueError):
        GitHubGateway("example.com/owner/repo", "fake")


def request_with(mock_http, statuses: list[int], method: str = "GET"):
    """Run one request against scripted statuses; return result, calls, sleeps."""
    import httpx2

    answers = list(statuses)
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.headers["authorization"])
        status = answers.pop(0)
        return httpx2.Response(status, json={"ok": True} if status == 200 else {})

    sleeps = mock_http(handler)
    try:
        result = GitHubGateway("owner/repository", "fake")._request(method, "pulls/1")
    except RuntimeError as error:
        result = error
    return result, calls, sleeps


def test_server_errors_are_retried_with_backoff(mock_http) -> None:
    """500, 500, 200 succeeds after 1 s and 2 s pauses, with the token on every attempt."""
    result, calls, sleeps = request_with(mock_http, [500, 500, 200])
    assert result == {"ok": True} and calls == ["Bearer fake"] * 3 and sleeps == [1, 2]


def test_persistent_server_error_raises_after_four_attempts(mock_http) -> None:
    """Four 500 answers raise and wait 1, 2 and 4 seconds."""
    result, calls, sleeps = request_with(mock_http, [500, 500, 500, 500])
    assert isinstance(result, RuntimeError) and "HTTP 500" in str(result)
    assert len(calls) == 4 and sleeps == [1, 2, 4]


def test_client_errors_and_posts_are_not_retried(mock_http) -> None:
    """A 404 is final; a POST is not repeated, so no comment is duplicated."""
    result, calls, _ = request_with(mock_http, [404, 200])
    assert isinstance(result, RuntimeError) and len(calls) == 1
    result, calls, _ = request_with(mock_http, [500, 200], method="POST")
    assert isinstance(result, RuntimeError) and len(calls) == 1


def test_redirect_is_an_error_and_not_followed(mock_http) -> None:
    """A 302 to another host is reported, the token never leaves api.github.com."""
    import httpx2

    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(302, headers={"Location": "https://evil.example/"})

    mock_http(handler)
    with pytest.raises(RuntimeError, match="HTTP 302"):
        GitHubGateway("owner/repository", "fake")._request("GET", "pulls/1")
    assert hosts == ["api.github.com"]


def test_owner_login_keeps_github_capitalization() -> None:
    """`owner.login` is returned as GitHub spells it."""
    from unittest.mock import patch

    from tools.lib_github import GitHubGateway

    gateway = GitHubGateway("iMalkav/chess", "token")
    with patch.object(
        GitHubGateway, "_request", return_value={"owner": {"login": "iMalkav"}}
    ) as request:
        assert gateway.owner_login() == "iMalkav"
    request.assert_called_once_with("GET", "")
    with (
        patch.object(GitHubGateway, "_request", return_value={"owner": {}}),
        pytest.raises(ValueError),
    ):
        gateway.owner_login()



def assignee_gateway(mock_http, status: int):
    """A gateway whose assignee lookups answer with one status; returns it and the paths."""
    import httpx2

    paths: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        return httpx2.Response(status)

    sleeps = mock_http(handler)
    return GitHubGateway("owner/repository", "fake"), paths, sleeps


@pytest.mark.parametrize(("status", "expected"), [(204, True), (404, False)])
def test_can_be_assigned_reads_the_status_only(mock_http, status, expected) -> None:
    """204 has no body, so the answer is read from the status, not parsed as JSON."""
    gateway, paths, _ = assignee_gateway(mock_http, status)
    assert gateway.can_be_assigned("Co-Author") is expected
    assert paths == ["/repos/owner/repository/assignees/Co-Author"]


@pytest.mark.parametrize("status", [200, 202, 403])
def test_can_be_assigned_raises_on_other_answers(mock_http, status) -> None:
    """Only 204 is yes and only 404 is no; any other answer is an error with its status."""
    from tools.lib_github import GitHubError

    gateway, paths, _ = assignee_gateway(mock_http, status)
    with pytest.raises(GitHubError, match=f"HTTP {status}") as caught:
        gateway.can_be_assigned("author")
    assert caught.value.status == status
    assert len(paths) == 1


@pytest.mark.parametrize("login", ["", "-author", "a/b", "../x", "a" * 40])
def test_can_be_assigned_rejects_impossible_logins(mock_http, login) -> None:
    """A login that GitHub cannot have is no, without a request."""
    gateway, paths, _ = assignee_gateway(mock_http, 204)
    assert gateway.can_be_assigned(login) is False
    assert paths == []


def test_repository_returns_the_object() -> None:
    """The repository answer is a JSON object; owner_login keeps its ValueError."""
    gateway = GitHubGateway("owner/repository", "fake")
    data = {"owner": {"id": 1, "login": "Owner", "type": "User"}, "fork": False}
    with patch.object(gateway, "_request", return_value=data):
        assert gateway.repository() == data
        assert gateway.owner_login() == "Owner"
    with patch.object(gateway, "_request", return_value=[]):
        with pytest.raises(ValueError):
            gateway.owner_login()


@pytest.mark.parametrize(
    "repository", ["../user", "./user", "owner/..", "owner/.", "../..", "owner/../x"]
)
def test_dot_segments_are_not_a_repository(repository) -> None:
    """The HTTP client would resolve `..` into another API path, with the token."""
    with pytest.raises(ValueError):
        GitHubGateway(repository, "fake")


def test_names_with_dots_are_still_repositories() -> None:
    """Dots inside a name are allowed, as on GitHub."""
    for repository in ("owner/.github", "owner/app.js", "owner/..x", "my.org/app"):
        GitHubGateway(repository, "fake")


# --- redirects of a renamed repository ---

def gateway_with(mock_http, table):
    seen = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append((req.method, str(req.url), req.headers.get("authorization")))
        return table[str(req.url)]

    mock_http(handler)
    return GitHubGateway("Old/Name", "tok"), seen


NEW = {
    "full_name": "New/Name",
    "owner": {"login": "New", "id": 5, "type": "User"},
    "fork": False,
}


def test_owner_login_follows_rename(mock_http):
    """Regression PD-710 #2: 301 to /repositories/<id> is followed."""
    gateway, seen = gateway_with(
        mock_http,
        {
            "https://api.github.com/repos/Old/Name": httpx2.Response(
                301, headers={"Location": "https://api.github.com/repositories/123"}
            ),
            "https://api.github.com/repositories/123": httpx2.Response(200, json=NEW),
        },
    )
    assert gateway.owner_login() == "New"
    assert len(seen) == 2 and seen[1][2] == "Bearer tok"


def test_repository_follows_rename(mock_http):
    gateway, _ = gateway_with(
        mock_http,
        {
            "https://api.github.com/repos/Old/Name": httpx2.Response(
                301, headers={"Location": "https://api.github.com/repositories/123"}
            ),
            "https://api.github.com/repositories/123": httpx2.Response(200, json=NEW),
        },
    )
    assert gateway.repository()["full_name"] == "New/Name"


def test_foreign_redirect_is_github_error(mock_http):
    gateway, seen = gateway_with(
        mock_http,
        {
            "https://api.github.com/repos/Old/Name": httpx2.Response(
                301, headers={"Location": "https://evil.test/x"}
            )
        },
    )
    with pytest.raises(GitHubError) as error:
        gateway.owner_login()
    assert error.value.status == 301 and len(seen) == 1


def test_can_be_assigned_after_redirect(mock_http):
    gateway, _ = gateway_with(
        mock_http,
        {
            "https://api.github.com/repos/Old/Name/assignees/bob": httpx2.Response(
                301,
                headers={
                    "Location": "https://api.github.com/repositories/123/assignees/bob"
                },
            ),
            "https://api.github.com/repositories/123/assignees/bob": httpx2.Response(
                204
            ),
        },
    )
    assert gateway.can_be_assigned("bob") is True




def test_paged_reads_every_page_and_keeps_the_collection_key() -> None:
    """A full page asks for the next one; a short page ends the collection."""
    pages = [
        {"items": [{"id": i} for i in range(100)]},
        {"items": [{"id": 100}]},
    ]
    gateway = GitHubGateway("owner/repository", "fake")
    with patch.object(gateway, "_request", side_effect=pages) as request:
        assert len(paged(gateway, "things?a=1", "items")) == 101
    assert request.call_args_list[1].args[1] == "things?a=1&per_page=100&page=2"


@pytest.mark.parametrize("answer", [{}, [1], {"items": "x"}])
def test_paged_refuses_a_malformed_collection(answer) -> None:
    gateway = GitHubGateway("owner/repository", "fake")
    with patch.object(gateway, "_request", return_value=answer):
        with pytest.raises(ValueError, match="Invalid GitHub collection"):
            paged(gateway, "things", "items")
