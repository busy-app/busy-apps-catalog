"""Write access of the PR author to the source repository, as GitHub shows it."""

import re
import sys
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

import yaml

from tools.check_catalog import source_repository
from tools.check_registry import outcome
from tools.lib_github import GitHubError

# What the check found, passed from the prepare job to the report job as one word.
REASONS: dict[str, str] = {
    "owner": "the PR author owns the source repository",
    "collaborator": "the PR author is a collaborator on the source repository",
    "fork": "the source repository is a fork",
    "organization": "the source repository belongs to an organization",
    "not_collaborator": (
        "the PR author is neither the owner of the source repository nor a collaborator on it"
    ),
    "missing": (
        "GitHub has no public repository at the origin: it was deleted or made private"
    ),
    "redirected": (
        "GitHub redirected the lookup of the source repository and the redirect was not "
        "followed (another host, no address or too many hops)"
    ),
    "unavailable": "GitHub did not answer",
    "error": "the check itself failed; the trace is in the run log",
}
CONFIRMED = frozenset({"owner", "collaborator"})
# The check did not run: GitHub did not answer, or the check failed on our side.
NOT_RUN = frozenset({"redirected", "unavailable", "error"})
# A renamed or moved repository is followed by the HTTP client, so only a gone one is missing.
MISSING = frozenset({404, 410, 451})
REDIRECTED = frozenset({301, 302, 307, 308})
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class SourceRepository(Protocol):
    """The GitHub API calls the check needs about the source repository."""

    def repository(self) -> dict:
        """The repository as the API returns it."""

    def can_be_assigned(self, login: str) -> bool:
        """Whether the login can be assigned to issues in the repository."""


def decide(
    repository: Mapping[str, object],
    author_id: object,
    author_login: str,
    can_assign: Callable[[], bool],
) -> str:
    """
    Classify the PR author against the source repository; see `REASONS`.

    A fork is never confirmed: its owner has write access to the copy, not to the app it
    was forked from. In an organization's repository a member with read access can be
    assigned too, so only a repository of a user account is checked further. The owner is
    matched by account id, which a renamed or reused login does not change; without an id
    the logins of the same moment are compared.
    """
    owner = repository.get("owner")
    if not isinstance(owner, dict):
        raise ValueError("Repository response has no owner")
    fork = repository.get("fork")
    if fork is True:
        return "fork"
    if fork is not False:
        raise ValueError("Repository response has no fork flag")
    if owner.get("type") == "Organization":
        return "organization"
    if owner.get("type") != "User":
        raise ValueError("Repository owner is neither a user nor an organization")
    if isinstance(author_id, int):
        is_owner = owner.get("id") == author_id
    else:
        login = owner.get("login")
        is_owner = isinstance(login, str) and login.lower() == author_login.lower()
    if is_owner:
        return "owner"
    return "collaborator" if can_assign() else "not_collaborator"


def source_authorship(
    source: Callable[[str], SourceRepository],
    manifest: Path,
    login: str,
    author_id: object,
) -> str:
    """
    The reason for a PR whose manifest is at `manifest`, or "" if it names no repository.

    A manifest that does not name a GitHub repository is reported by the manifest checks,
    so it adds nothing here. A failed lookup is `missing`, `redirected` or `unavailable`, a fault of this
    check is `error`; none of them is a verdict on the author.
    """
    try:
        name = source_repository(manifest.read_bytes())
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return ""
    try:
        gateway = source(name)
        repository = gateway.repository()
        reason = decide(repository, author_id, login, lambda: gateway.can_be_assigned(login))
        # The lookup followed a redirect: the origin in the manifest is stale.
        current = repository.get("full_name")
        if (
            isinstance(current, str)
            and REPOSITORY_NAME.fullmatch(current)
            and current.lower() != name.lower()
        ):
            reason = f"{reason}@{current}"
        return reason
    except GitHubError as error:
        if error.status in MISSING:
            return "missing"
        return "redirected" if error.status in REDIRECTED else "unavailable"
    except ValueError:
        # An answer of an unexpected shape, malformed JSON included.
        return "unavailable"
    except Exception:  # noqa: BLE001
        # Our fault, not GitHub's: it must not read as "GitHub did not answer". The
        # check never blocks, so it is reported as not run; the trace stays in the job log.
        traceback.print_exc(file=sys.stderr)
        return "error"


def split_reason(value: str) -> tuple[str, str]:
    """`reason` and, after an `@`, the full name the repository moved to ("" if it did not)."""
    reason, _, moved = value.partition("@")
    return reason, moved if REPOSITORY_NAME.fullmatch(moved) else ""


def authorship_finding(reason: str) -> dict[str, str] | None:
    """The `authorship` warning for a reason; None when confirmed or not checked."""
    if reason and reason not in REASONS:
        raise ValueError("Unknown authorship reason")
    if not reason or reason in CONFIRMED:
        return None
    result = "not_run" if reason in NOT_RUN else "fail"
    return outcome("authorship", result, REASONS[reason])
