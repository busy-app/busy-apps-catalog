"""Tests for selecting merged PR publication inputs."""

import base64
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from tools.lib_github import GitHubError, GitHubGateway
from tools.publish_discover import discover, find_merged_pr

MANIFEST = (
    b"sourcecode:\n  location:\n    origin: https://github.com/imalkav/clock.git\n"
    b"    commit_sha: " + b"a" * 40 + b"\n"
)


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch):
    """Record the retry pauses instead of sleeping."""
    pauses = []
    monkeypatch.setattr("tools.publish_discover.time.sleep", pauses.append)
    return pauses


def test_discover_approved_run(tmp_path: Path) -> None:
    """
    Resolve an approved merge and matching trusted run using fake API responses.

    The source manifest is saved as data without executing PR code.
    """
    merge, head = "a" * 40, "b" * 40
    gateway = Mock()
    gateway._request.side_effect = [
        [
            {
                "number": 7,
                "merge_commit_sha": merge,
                "merged_at": "now",
                "state": "closed",
                "head": {"sha": head},
                "user": {"login": "author"},
            }
        ],
        [{"filename": "applications/app.busy.clock/manifest.yml", "status": "added"}],
        [
            {
                "user": {"login": "reviewer", "type": "User"},
                "state": "APPROVED",
                "commit_id": head,
                "submitted_at": "2026-01-01T00:00:00Z",
            }
        ],
        {
            "encoding": "base64",
            "content": base64.b64encode(MANIFEST).decode(),
        },
        {
            "artifacts": [
                {
                    "name": f"results-{head}",
                    "expired": False,
                    "workflow_run": {"id": 42},
                }
            ]
        },
        {
            "id": 42,
            "path": ".github/workflows/pipeline.yml",
            "run_number": 3,
            "run_attempt": 1,
            "event": "workflow_run",
            "head_branch": "main",
            "conclusion": "success",
        },
        {
            "artifacts": [
                {"name": f"build-{head}", "expired": False},
                {"name": f"results-{head}", "expired": False},
            ]
        },
    ]
    with patch.object(
        GitHubGateway, "owner_login", autospec=True, return_value="iMalkav"
    ) as owner:
        result = discover(gateway, merge, tmp_path / "approved")
    assert owner.call_args.args[0]._repository == "imalkav/clock"
    assert result["author"] == "iMalkav"
    assert result["run_id"] == 42 and result["approved_by"] == "reviewer"
    assert result["build_artifact"] == f"build-{head}"
    assert result["kind"] == "publish"
    assert (tmp_path / "approved" / "manifest.yml").read_bytes() == MANIFEST


def test_discover_rejects_direct_push(tmp_path: Path) -> None:
    """
    Reject pushes with no associated merged pull request.

    No manifest is written for an unapproved direct push.
    """
    gateway = Mock()
    gateway._request.return_value = []
    with pytest.raises(ValueError, match="merged pull"):
        discover(gateway, "a" * 40, tmp_path / "approved")
    assert not (tmp_path / "approved").exists()


def test_maintenance_merge_skips_publication(tmp_path: Path, capsys) -> None:
    """
    Skip non-application merges before looking up approvals or artifacts.

    No manifest directory or publication inputs are produced for maintenance changes.
    """
    gateway = Mock()
    sha = "a" * 40
    gateway._request.side_effect = [
        [
            {
                "number": 1,
                "merge_commit_sha": sha,
                "merged_at": "now",
                "state": "closed",
                "head": {"sha": "b" * 40},
                "user": {"login": "author"},
            }
        ],
        [{"filename": "tools/lib_build.py", "status": "modified"}],
    ]
    assert discover(gateway, sha, tmp_path / "approved") == {"skip": "true"}
    assert gateway._request.call_count == 2
    assert not (tmp_path / "approved").exists()
    assert "publication skipped" in capsys.readouterr().out


def merged(merge: str) -> dict:
    """A merged pull request as GitHub returns it."""
    return {
        "number": 7,
        "merge_commit_sha": merge,
        "merged_at": "now",
        "state": "closed",
    }


def test_pr_not_linked_yet_is_retried(no_pauses) -> None:
    """Right after the merge the commit has no PR: 0 results, then 1 gives the PR."""
    merge = "a" * 40
    gateway = Mock()
    gateway._request.side_effect = [[], [], [merged(merge)]]
    assert find_merged_pr(gateway, merge)["number"] == 7
    assert no_pauses == [2, 4]


def test_missing_pr_fails_after_all_pauses(no_pauses) -> None:
    """A commit that never gets a PR (direct push) fails after 2, 4, 8 and 16 s."""
    gateway = Mock()
    gateway._request.return_value = []
    with pytest.raises(ValueError, match="exactly one"):
        find_merged_pr(gateway, "a" * 40)
    assert no_pauses == [2, 4, 8, 16]


def test_two_prs_fail_at_once(no_pauses) -> None:
    """More than one candidate is not retried."""
    merge = "a" * 40
    gateway = Mock()
    gateway._request.return_value = [merged(merge), merged(merge)]
    with pytest.raises(ValueError, match="exactly one"):
        find_merged_pr(gateway, merge)
    assert no_pauses == []


def removal_gateway(statuses: list[tuple[str, str]], folder_gone: bool = True) -> Mock:
    """A merged removal PR: files, an approval and the folder check at the merge commit."""
    merge, head = "a" * 40, "b" * 40
    gateway = Mock()
    answers = [
        [
            {
                "number": 9,
                "merge_commit_sha": merge,
                "merged_at": "now",
                "state": "closed",
                "head": {"sha": head},
                "user": {"login": "author"},
            }
        ],
        [{"filename": name, "status": status} for status, name in statuses],
        [
            {
                "user": {"login": "reviewer", "type": "User"},
                "state": "APPROVED",
                "commit_id": head,
                "submitted_at": "2026-01-01T00:00:00Z",
            }
        ],
    ]
    if folder_gone:
        answers.append(RuntimeError("GitHub API returned HTTP 404"))
    gateway._request.side_effect = answers
    return gateway


def test_discover_recognises_a_removal(tmp_path: Path) -> None:
    """A deleted application folder is a `remove`: no manifest, no artifacts, no run lookup."""
    gateway = removal_gateway([("removed", "applications/app.busy.clock/manifest.yml")])
    result = discover(gateway, "a" * 40, tmp_path / "approved")
    assert result == {
        "skip": "false",
        "kind": "remove",
        "pr_number": 9,
        "head_sha": "b" * 40,
        "merge_sha": "a" * 40,
        "app_id": "app.busy.clock",
        "approved_by": "reviewer",
    }
    assert not (tmp_path / "approved").exists()
    paths = [call.args[1] for call in gateway._request.call_args_list]
    assert not any("actions/" in path for path in paths)


def test_a_removal_without_an_approval_is_refused(tmp_path: Path) -> None:
    """Approval is as required for removing as for publishing."""
    gateway = removal_gateway([("removed", "applications/app.busy.clock/manifest.yml")])
    answers = list(gateway._request.side_effect)
    answers[2] = []
    gateway._request.side_effect = answers
    with pytest.raises(ValueError, match="approval"):
        discover(gateway, "a" * 40, tmp_path / "approved")


def test_a_folder_that_remains_is_not_published_or_removed(tmp_path: Path) -> None:
    """Deleting a manifest but keeping the folder is not a removal and not a publication."""
    gateway = removal_gateway(
        [("removed", "applications/app.busy.clock/manifest.yml")], folder_gone=False
    )
    gateway._request.side_effect = [*gateway._request.side_effect, {"type": "dir"}]
    with pytest.raises(ValueError, match="one application manifest"):
        discover(gateway, "a" * 40, tmp_path / "approved")


@pytest.mark.parametrize(
    ("origin", "repository"),
    [
        (
            "https://github.com/iMalkav/busybar-world-clock.git",
            "iMalkav/busybar-world-clock",
        ),
        (
            "https://github.com/iMalkav/busybar-world-clock",
            "iMalkav/busybar-world-clock",
        ),
        ("https://github.com/a/b.github.io.git", "a/b.github.io"),
    ],
)
def test_source_repository_is_the_api_name(origin: str, repository: str) -> None:
    """`.git` from the template is dropped: `repos/<owner>/<repo>.git` is 404 in the API."""
    from tools.publish_discover import source_repository

    manifest = f"sourcecode:\n  location:\n    origin: {origin}\n".encode()
    assert source_repository(manifest) == repository


@pytest.mark.parametrize(
    "origin",
    [
        "https://gitlab.com/iMalkav/busybar-world-clock.git",
        "http://github.com/iMalkav/busybar-world-clock",
        "https://github.com/iMalkav/.git",
        "https://github.com/iMalkav/busybar-world-clock/tree/main",
        "https://github.com/../user",
        "https://github.com/owner/..",
        "https://github.com/owner/...git",
        "https://github.com/./meta",
    ],
)
def test_source_repository_refuses_other_origins(origin: str) -> None:
    """Only a GitHub repository address leads to an owner lookup, with a clear error."""
    from tools.publish_discover import source_repository

    manifest = f"sourcecode:\n  location:\n    origin: {origin}\n".encode()
    with pytest.raises(ValueError, match="Invalid source repository"):
        source_repository(manifest)


# --- announcing the PR and reporting a discover failure ---

MERGE = "a" * 40
HEAD = "b" * 40
ANNOUNCE_MANIFEST = (
    b"sourcecode:\n  location:\n    origin: https://github.com/imalkav/clock.git\n"
    b"    commit_sha: " + b"a" * 40 + b"\n"
)


class AnnounceGateway:
    """Routes by path; the pipeline run lookup fails with `run_error`."""

    def __init__(self, prs, run_error=None):
        self.prs = prs
        self.run_error = run_error
        self._token = "t"
        self.calls: list[str] = []

    def _request(self, method, path, *a):
        self.calls.append(path)
        if path.startswith("commits/") or "pulls?" in path or path.endswith("/pulls"):
            return self.prs
        if path.endswith("/files") or "/files?" in path:
            return [
                {
                    "filename": "applications/app.busy.clock/manifest.yml",
                    "status": "added",
                }
            ]
        if "/reviews" in path:
            return [
                {
                    "user": {"login": "rev", "type": "User"},
                    "state": "APPROVED",
                    "commit_id": HEAD,
                    "submitted_at": "2026-01-01T00:00:00Z",
                }
            ]
        if path.startswith("contents/"):
            return {
                "encoding": "base64",
                "content": base64.b64encode(ANNOUNCE_MANIFEST).decode(),
            }
        if self.run_error:
            raise self.run_error
        raise ValueError("No successful run with approved artifacts")

    def owner_login(self):
        return "iMalkav"


def merged_pull():
    return {
        "number": 7,
        "merge_commit_sha": MERGE,
        "merged_at": "now",
        "state": "closed",
        "head": {"sha": HEAD},
        "user": {"login": "author"},
    }


@pytest.fixture(autouse=True)
def no_network_owner(monkeypatch):
    # The source repository's owner is read from GitHub: never from the network in a test.
    monkeypatch.setattr(
        "tools.lib_github.GitHubGateway.owner_login", lambda self: "iMalkav"
    )


def test_announce_happens_before_a_late_failure(tmp_path: Path):
    from tools.publish_discover import discover

    announced = []
    gateway = AnnounceGateway([merged_pull()])
    with pytest.raises(ValueError, match="No successful run"):
        discover(gateway, MERGE, tmp_path / "o", announce=announced.append)
    assert announced == [{"pr_number": 7, "merge_sha": MERGE}]


def test_announce_not_called_without_a_pr(tmp_path: Path):
    from tools.publish_discover import discover

    announced = []
    with pytest.raises(ValueError):
        discover(AnnounceGateway([]), MERGE, tmp_path / "o", announce=announced.append)
    assert announced == []


def test_failure_reason_no_run():
    from tools.publish_discover import failure_reason

    text = failure_reason(ValueError("No successful run with approved artifacts"))
    assert "pipeline run" in text and "new pull request" in text and "cannot be restarted" in text


def test_failure_reason_source_missing():
    from tools.publish_discover import SourceMissing, failure_reason

    text = failure_reason(SourceMissing())
    assert "source repository" in text and "not found" in text


def test_failure_reason_generic_hides_message():
    from tools.publish_discover import failure_reason

    text = failure_reason(RuntimeError("token ghp_SECRET https://x.test/boom"))
    assert (
        text
        and "ghp_SECRET" not in text
        and "https://" not in text
        and "boom" not in text
    )


def run_main(monkeypatch, tmp_path, fake_discover, argv=None):
    from tools import publish_discover

    out = tmp_path / "gh_output"
    out.write_text("")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "tok-SECRET")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(publish_discover, "GitHubGateway", lambda repo, token: object())
    monkeypatch.setattr(publish_discover, "discover", fake_discover)
    monkeypatch.setattr(
        "sys.argv",
        ["publish_discover"]
        + (argv or ["--merge", MERGE, "--output", str(tmp_path / "approved")]),
    )
    code = publish_discover.main()
    return code, out.read_text()


def test_main_failure_writes_reason_and_announced_keys(monkeypatch, tmp_path, capsys):
    def fake(gateway, merge, output, announce=None):
        announce({"pr_number": 7, "merge_sha": merge})
        raise ValueError("No successful run with approved artifacts")

    code, text = run_main(monkeypatch, tmp_path, fake)
    captured = capsys.readouterr()
    assert code == 1
    lines = text.splitlines()
    assert "pr_number=7" in lines and f"merge_sha={MERGE}" in lines
    assert any(line.startswith("failure=") and "pipeline run" in line for line in lines)
    assert "tok-SECRET" not in captured.out + captured.err + text


def test_main_failure_without_pr_still_writes_failure(monkeypatch, tmp_path):
    def fake(gateway, merge, output, announce=None):
        raise ValueError("odd")

    code, text = run_main(monkeypatch, tmp_path, fake)
    assert code == 1 and "failure=" in text and "pr_number" not in text


def test_main_success_writes_result_keys(monkeypatch, tmp_path):
    def fake(gateway, merge, output, announce=None):
        return {"skip": "true"}

    code, text = run_main(monkeypatch, tmp_path, fake)
    assert code == 0
    assert "skip=true" in text.splitlines() and "failure=" not in text


def test_a_404_from_our_own_repository_is_not_a_missing_source():
    """A deleted run (our API) must not read as "the source repository was deleted"."""
    from tools.publish_discover import failure_reason

    assert "source repository" not in failure_reason(GitHubError(404))


def test_an_owner_lookup_404_becomes_source_missing(tmp_path, monkeypatch):
    from tools.publish_discover import SourceMissing, discover

    def gone(self):
        raise GitHubError(404)

    monkeypatch.setattr("tools.lib_github.GitHubGateway.owner_login", gone)
    with pytest.raises(SourceMissing):
        discover(AnnounceGateway([merged_pull()]), MERGE, tmp_path / "o")


def test_a_repository_transferred_to_another_owner_stops_discovery(tmp_path, monkeypatch):
    """The redirect leads to another account: no author is taken from it."""
    from tools.publish_discover import SourceTransferred

    monkeypatch.setattr(
        "tools.lib_github.GitHubGateway.owner_login", lambda self: "SomeoneElse"
    )
    with pytest.raises(SourceTransferred):
        discover(AnnounceGateway([merged_pull()]), MERGE, tmp_path / "o")


def test_a_repository_renamed_by_the_same_owner_goes_on(tmp_path):
    """The owner matches the one in `origin` (case aside): the run lookup is reached."""
    with pytest.raises(ValueError, match="No successful run"):
        discover(AnnounceGateway([merged_pull()]), MERGE, tmp_path / "o")


def test_failure_reason_transferred_names_the_maintainer():
    from tools.publish_discover import SourceTransferred, failure_reason

    text = failure_reason(SourceTransferred())
    assert "transferred to another owner" in text and "maintainer has to decide" in text


class Reviewed(AnnounceGateway):
    """The same API with other reviews."""

    def __init__(self, prs, reviews):
        super().__init__(prs)
        self.reviews = reviews

    def _request(self, method, path, *a):
        if "/reviews" in path:
            return self.reviews
        return super()._request(method, path, *a)


def review(state, login="rev"):
    return {
        "user": {"login": login, "type": "User"},
        "state": state,
        "commit_id": HEAD,
        "submitted_at": "2026-01-01T00:00:00Z",
    }


@pytest.mark.parametrize(
    ("reviews", "expected"),
    [
        ([], "no current approval from another reviewer"),
        ([review("CHANGES_REQUESTED")], "requested changes"),
    ],
)
def test_approval_errors_have_their_own_reasons(tmp_path, reviews, expected):
    from tools.lib_merge import ApprovalError
    from tools.publish_discover import failure_reason

    with pytest.raises(ApprovalError) as error:
        discover(Reviewed([merged_pull()], reviews), MERGE, tmp_path / "o")
    text = failure_reason(error.value)
    assert expected in text and "again" not in text and "restart" not in text


class TwoApps(AnnounceGateway):
    def _request(self, method, path, *a):
        if path.endswith("/files") or "/files?" in path:
            return [
                {"filename": "applications/app.busy.clock/manifest.yml", "status": "added"},
                {"filename": "applications/app.busy.other/manifest.yml", "status": "added"},
            ]
        return super()._request(method, path, *a)


def test_a_merge_that_is_not_one_app_is_not_reported(tmp_path):
    from tools.publish_discover import NotReportable

    with pytest.raises(NotReportable, match="one application manifest"):
        discover(TwoApps([merged_pull()]), MERGE, tmp_path / "o")


def test_main_marks_a_not_reportable_failure_quiet(monkeypatch, tmp_path):
    from tools.publish_discover import NotReportable

    def fake(gateway, merge, output, announce=None):
        announce({"pr_number": 7, "merge_sha": merge})
        raise NotReportable("Merged PR must contain one application manifest")

    code, text = run_main(monkeypatch, tmp_path, fake)
    assert code == 1 and "quiet=true" in text.splitlines()


def test_main_failure_is_not_quiet_by_default(monkeypatch, tmp_path):
    def fake(gateway, merge, output, announce=None):
        raise ValueError("odd")

    _, text = run_main(monkeypatch, tmp_path, fake)
    assert "quiet" not in text


def test_failure_reason_unfollowed_redirect_is_not_a_generic_failure():
    from tools.publish_discover import failure_reason

    text = failure_reason(GitHubError(302))
    assert "redirected" in text and "maintainer has to look" in text


def test_failure_reason_generic_may_be_temporary():
    from tools.publish_discover import failure_reason

    assert "publish again" in failure_reason(RuntimeError("x"))
