"""Tests for the write access rule without network access."""

from pathlib import Path

import pytest

from tools.check_registry import blocks
from tools.lib_authorship import (
    MISSING,
    REASONS,
    authorship_finding,
    decide,
    source_authorship,
    split_reason,
)
from tools.lib_github import GitHubError


def repository(owner_type="User", owner_id=1, fork=False, login="Owner"):
    """A repository as the GitHub API describes it, reduced to what the rule reads."""
    return {"owner": {"id": owner_id, "login": login, "type": owner_type}, "fork": fork}


def never():
    """The rule must not ask about the login."""
    raise AssertionError("asked whether the login can be assigned")


@pytest.mark.parametrize(
    ("data", "author_id", "login", "assignable", "reason"),
    [
        (repository(owner_id=7), 7, "x", never, "owner"),
        (repository(owner_id=7), 8, "Owner", lambda: True, "collaborator"),
        (repository(owner_id=7), 8, "x", lambda: False, "not_collaborator"),
        (repository(owner_id=7), None, "owner", never, "owner"),
        (repository(owner_id=7), None, "x", lambda: True, "collaborator"),
        (repository(owner_id=7), "7", "x", lambda: False, "not_collaborator"),
        (repository("Organization", 7), 7, "Owner", never, "organization"),
        (repository(owner_id=7, fork=True), 7, "Owner", never, "fork"),
        (repository("Organization", fork=True), 7, "x", never, "fork"),
    ],
)
def test_decide(data, author_id, login, assignable, reason):
    """
    Only a user's own or shared repository that is not a fork is confirmed.

    The owner is matched by id; the login is compared only when the id is missing.
    """
    assert decide(data, author_id, login, assignable) == reason


@pytest.mark.parametrize(
    "data",
    [
        {"owner": {"id": 1, "type": "User"}},
        {"owner": {"id": 1, "type": "User"}, "fork": "false"},
        {"owner": {"id": 1, "type": "Bot"}, "fork": False},
        {"owner": None, "fork": False},
    ],
)
def test_decide_refuses_an_unexpected_answer(data):
    """An odd API answer is not read as a verdict."""
    with pytest.raises(ValueError):
        decide(data, 1, "a", lambda: True)


class Gateway:
    """A source repository that answers from data or fails like the API adapter."""

    def __init__(self, data=None, assignable=False, error=None):
        self.data = data or repository()
        self.assignable = assignable
        self.error = error
        self.logins: list[str] = []

    def repository(self):
        if self.error:
            raise self.error
        return self.data

    def can_be_assigned(self, login):
        self.logins.append(login)
        return self.assignable


def manifest(tmp_path: Path, origin: str) -> Path:
    path = tmp_path / "manifest.yml"
    path.write_text(
        f"sourcecode:\n  type: git\n  location:\n    origin: {origin}\n", encoding="utf-8"
    )
    return path


def test_source_authorship_opens_the_origin_and_asks_with_the_pr_login(tmp_path):
    """`.git` is dropped for the API, and the login is passed exactly as GitHub gave it."""
    gateway = Gateway(repository(owner_id=7), assignable=True)
    opened = []

    def source(name):
        opened.append(name)
        return gateway

    path = manifest(tmp_path, "https://github.com/Owner/app.git")
    assert source_authorship(source, path, "Co-Author", 8) == "collaborator"
    assert opened == ["Owner/app"]
    assert gateway.logins == ["Co-Author"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (GitHubError(301), "redirected"),
        (GitHubError(308), "redirected"),
        (GitHubError(404), "missing"),
        (GitHubError(451), "missing"),
        (GitHubError(403), "unavailable"),
        (GitHubError(None), "unavailable"),
        (ValueError("odd"), "unavailable"),
    ],
)
def test_failed_lookup_is_missing_redirected_or_unavailable(tmp_path, error, reason):
    """A gone repository is named as such; a redirect that fails is a retry."""
    path = manifest(tmp_path, "https://github.com/owner/app")
    assert source_authorship(lambda name: Gateway(error=error), path, "a", 1) == reason


@pytest.mark.parametrize("error", [TypeError("odd"), KeyError("owner"), RuntimeError("odd")])
def test_a_fault_of_the_check_is_not_blamed_on_github(tmp_path, capsys, error):
    """A bug in the check is `error`, with the trace in the job log, not "GitHub did not answer"."""
    path = manifest(tmp_path, "https://github.com/owner/app")
    assert source_authorship(lambda name: Gateway(error=error), path, "a", 1) == "error"
    assert type(error).__name__ in capsys.readouterr().err


def test_unexpected_assignee_answer_is_unavailable(tmp_path):
    """An assignee answer other than 204 or 404 is not write access: the check did not run."""

    class Unexpected(Gateway):
        def can_be_assigned(self, login):
            raise GitHubError(200)

    gateway = Unexpected(repository(owner_id=7))
    path = manifest(tmp_path, "https://github.com/owner/app")
    assert source_authorship(lambda name: gateway, path, "a", 8) == "unavailable"


@pytest.mark.parametrize(
    "content",
    [
        "sourcecode:\n  type: git\n  location:\n    origin: https://gitlab.com/owner/app\n",
        "sourcecode:\n  type: git\n  location:\n    origin: https://github.com/owner/.git\n",
        "sourcecode:\n  type: git\n  location:\n    origin: https://github.com/../user\n",
        "sourcecode:\n  type: git\n  location:\n    origin: https://github.com/owner/...git\n",
        "sourcecode: git\n",
        "a: [unclosed",
        "- a list\n",
    ],
)
def test_manifest_without_a_github_origin_adds_nothing(tmp_path, content):
    """The manifest checks report a bad origin; nothing is looked up with the token."""
    path = tmp_path / "manifest.yml"
    path.write_text(content, encoding="utf-8")
    assert source_authorship(lambda name: never(), path, "a", 1) == ""


def test_missing_manifest_adds_nothing(tmp_path):
    """No manifest was prepared, so there is nothing to look up."""
    assert source_authorship(lambda name: never(), tmp_path / "none.yml", "a", 1) == ""


def test_findings_are_warnings_only_for_what_github_did_not_confirm():
    """Confirmed is no entry at all; a failed lookup did not run; the rest are warnings."""
    results = {
        reason: (authorship_finding(reason) or {}).get("result") for reason in REASONS
    }
    assert results == {
        "owner": None,
        "collaborator": None,
        "fork": "fail",
        "organization": "fail",
        "not_collaborator": "fail",
        "missing": "fail",
        "redirected": "not_run",
        "unavailable": "not_run",
        "error": "not_run",
    }
    assert not any(blocks("authorship", result) for result in results.values() if result)
    assert authorship_finding("") is None
    with pytest.raises(ValueError):
        authorship_finding("maybe")


# --- a moved origin ---

class MovedSource:
    def __init__(self, data):
        self.data = data

    def repository(self):
        return self.data

    def can_be_assigned(self, login):
        return False


def moved_manifest(tmp_path: Path, origin: str) -> Path:
    path = tmp_path / "manifest.yml"
    path.write_text(
        f"sourcecode:\n  type: git\n  location:\n    origin: {origin}\n",
        encoding="utf-8",
    )
    return path


def moved_repo(full_name=None, owner_id=7):
    data = {"owner": {"id": owner_id, "login": "New", "type": "User"}, "fork": False}
    if full_name is not None:
        data["full_name"] = full_name
    return data


def test_missing_set_has_no_redirects():
    assert MISSING == frozenset({404, 410, 451})


def test_missing_reason_text():
    text = REASONS["missing"]
    assert "deleted or made private" in text
    assert "renamed" not in text and "moved" not in text


def test_moved_origin_appends_full_name(tmp_path):
    path = moved_manifest(tmp_path, "https://github.com/Old/Name.git")
    assert (
        source_authorship(lambda n: MovedSource(moved_repo("New/Name")), path, "x", 7)
        == "owner@New/Name"
    )


@pytest.mark.parametrize("full_name", ["Old/Name", "old/name", "OLD/NAME", None])
def test_same_name_any_case_is_plain(tmp_path, full_name):
    path = moved_manifest(tmp_path, "https://github.com/Old/Name")
    assert source_authorship(lambda n: MovedSource(moved_repo(full_name)), path, "x", 7) == "owner"


@pytest.mark.parametrize(
    "full_name", ["New", "a/b/c", "New/Na me", "New/Na`me", "<b>/x", "", "a/"]
)
def test_bad_full_name_is_ignored(tmp_path, full_name):
    path = moved_manifest(tmp_path, "https://github.com/Old/Name")
    assert source_authorship(lambda n: MovedSource(moved_repo(full_name)), path, "x", 7) == "owner"


def test_split_reason():
    assert split_reason("owner@New/Name") == ("owner", "New/Name")
    assert split_reason("owner") == ("owner", "")
    assert split_reason("") == ("", "")
