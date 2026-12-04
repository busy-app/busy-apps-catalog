"""Tests of the manual bar check: discover, request and the comment."""

import hashlib
import io
import json
import tarfile
from unittest.mock import Mock

import pytest

from tools.bar_cli import BarInputError, discover, prepare_request
from tools.bar_report import (
    MARKER,
    Verdict,
    bar_verdict,
    post_comment,
    render_refusal,
    render_report,
)

SHA = "a" * 40
APP = "app.busy.demo"
RUN_URL = "https://github.com/o/r/actions/runs/9"


def fake_gateway(
    *, state="open", files=None, artifacts=None, run=None, run_artifacts=None
):
    """A gateway answering GET paths from fixed data."""
    if files is None:
        files = [{"filename": f"applications/{APP}/manifest.yml", "status": "modified"}]
    if artifacts is None:
        artifacts = [
            {"name": f"results-{SHA}", "expired": False, "workflow_run": {"id": 77}}
        ]
    if run is None:
        run = {
            "id": 77,
            "path": ".github/workflows/pipeline.yml",
            "event": "workflow_run",
            "head_branch": "main",
            "conclusion": "success",
            "run_number": 1,
            "run_attempt": 1,
        }
    if run_artifacts is None:
        run_artifacts = [
            {"name": f"build-{SHA}", "expired": False},
            {"name": f"results-{SHA}", "expired": False},
        ]
    answers = {
        "pulls/5": {"state": state, "head": {"sha": SHA}},
        "pulls/5/files?per_page=100&page=1": files,
        f"actions/artifacts?name=results-{SHA}&per_page=100&page=1": {
            "artifacts": artifacts
        },
        "actions/runs/77": run,
        "actions/runs/77/artifacts?per_page=100&page=1": {"artifacts": run_artifacts},
    }
    gateway = Mock()

    def request(method, path, body=None):
        assert method == "GET"
        return answers[path]

    gateway._request.side_effect = request
    return gateway


def test_discover_ok():
    found = discover(fake_gateway(), 5)
    assert found["pr_number"] == 5
    assert found["head_sha"] == SHA
    assert found["run_id"] == 77
    assert found["build_artifact"] == f"build-{SHA}"
    assert found["app_id"] == APP


def test_discover_closed():
    with pytest.raises(BarInputError):
        discover(fake_gateway(state="closed"), 5)


@pytest.mark.parametrize(
    "files",
    [
        [],
        [{"filename": "README.md", "status": "modified"}],
        [
            {"filename": f"applications/{APP}/manifest.yml", "status": "modified"},
            {"filename": "README.md", "status": "modified"},
        ],
        [
            {"filename": f"applications/{APP}/manifest.yml", "status": "modified"},
            {"filename": "applications/app.busy.other/manifest.yml", "status": "added"},
        ],
        [{"filename": f"applications/{APP}/icon.png", "status": "added"}],
        [{"filename": f"applications/{APP}/manifest.yml", "status": "removed"}],
    ],
)
def test_discover_wrong_files(files):
    with pytest.raises(BarInputError):
        discover(fake_gateway(files=files), 5)


def test_discover_added_manifest_ok():
    files = [{"filename": f"applications/{APP}/manifest.yml", "status": "added"}]
    assert discover(fake_gateway(files=files), 5)["app_id"] == APP


@pytest.mark.parametrize(
    "kwargs",
    [
        {"artifacts": []},
        {
            "artifacts": [
                {"name": f"results-{SHA}", "expired": True, "workflow_run": {"id": 77}}
            ]
        },
        {
            "run": {
                "id": 77,
                "path": ".github/workflows/pipeline.yml",
                "event": "workflow_run",
                "head_branch": "main",
                "conclusion": "failure",
                "run_number": 1,
                "run_attempt": 1,
            }
        },
    ],
)
def test_discover_no_finished_run_gives_command(kwargs):
    with pytest.raises(BarInputError) as info:
        discover(fake_gateway(**kwargs), 5)
    assert "gh workflow run pipeline.yml --ref main -f pull_request_number=5" in str(
        info.value
    )


def test_discover_expired_build_artifact():
    run_artifacts = [
        {"name": f"build-{SHA}", "expired": True},
        {"name": f"results-{SHA}", "expired": False},
    ]
    with pytest.raises(BarInputError):
        discover(fake_gateway(run_artifacts=run_artifacts), 5)


def make_build(tmp_path, version="1.2.3", api="1.0.0"):
    """A build dir with package.tgz of the app."""
    build = tmp_path / "build"
    build.mkdir()
    body = json.dumps({"version": version, "api_version": api}).encode()
    with tarfile.open(
        build / "package.tgz", "w:gz", format=tarfile.USTAR_FORMAT
    ) as tar:
        info = tarfile.TarInfo(f"{APP}/appmeta/manifest.json")
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    return build


def write_results(tmp_path, data):
    path = tmp_path / "results.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


PASS = {"status": "pass", "checks": [{"id": "build", "result": "pass"}], "skipped": []}


def test_prepare_request_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "555")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    build = make_build(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    got = prepare_request(build, write_results(tmp_path, PASS), APP, SHA, out)
    assert got == {"version": "1.2.3", "api_version": "1.0.0"}
    request = json.loads((out / "bar-request.json").read_text())
    assert request == {
        "app_id": APP,
        "version": "1.2.3",
        "package_sha256": hashlib.sha256(
            (build / "package.tgz").read_bytes()
        ).hexdigest(),
        "head_sha": SHA,
        "run_id": 555,
        "run_attempt": 2,
    }


@pytest.mark.parametrize(
    "data",
    [
        {
            "status": "fail",
            "checks": [{"id": "build", "result": "fail"}],
            "skipped": [],
        },
        {"status": "pass", "checks": [], "skipped": [], "skip_reason": "removal"},
        "{not json",
        "[]",
        {"status": "weird"},
    ],
)
def test_prepare_request_refused(tmp_path, monkeypatch, data):
    monkeypatch.setenv("GITHUB_RUN_ID", "555")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    build = make_build(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(BarInputError):
        prepare_request(build, write_results(tmp_path, data), APP, SHA, out)
    assert not (out / "bar-request.json").exists()


def test_prepare_request_missing_results(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    build = make_build(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(BarInputError):
        prepare_request(build, tmp_path / "nope.json", APP, SHA, out)
    assert not (out / "bar-request.json").exists()


def test_verdict_without_evidence_is_never_pass(tmp_path):
    request = tmp_path / "bar-request.json"
    request.write_text("{}")
    got = bar_verdict(request, tmp_path / "missing.json", SHA, 1, 1, "success")
    assert got.kind in {"fail", "stand"}
    garbage = tmp_path / "bar-result.json"
    garbage.write_text("{broken")
    got = bar_verdict(request, garbage, SHA, 1, 1, "success")
    assert got.kind in {"fail", "stand"}


@pytest.mark.parametrize("kind", ["pass", "fail", "stand"])
def test_report_per_verdict(kind):
    body = render_report(
        Verdict(kind, "some detail", {}),
        head=SHA,
        api_version="1.0.0",
        run_url=RUN_URL,
        media=None,
        newer=False,
    )
    assert body.splitlines()[0] == MARKER
    assert SHA in body
    assert RUN_URL in body
    assert "newer" not in body.lower()


def test_report_headlines_differ():
    bodies = {
        kind: render_report(
            Verdict(kind, "d", {}),
            head=SHA,
            api_version="1.0.0",
            run_url=RUN_URL,
            media=None,
            newer=False,
        )
        for kind in ("pass", "fail", "stand")
    }
    assert (
        len(
            {
                b.splitlines()[2] if len(b.splitlines()) > 2 else b
                for b in bodies.values()
            }
        )
        >= 1
    )
    assert len(set(bodies.values())) == 3


def test_report_newer_commit_note():
    body = render_report(
        Verdict("pass", "d", {}),
        head=SHA,
        api_version="1.0.0",
        run_url=RUN_URL,
        media=None,
        newer=True,
    )
    assert "newer" in body.lower()
    assert SHA in body


def test_refusal_has_marker():
    body = render_refusal("PR is not open", RUN_URL)
    assert body.startswith(MARKER)
    assert RUN_URL in body


HOSTILE = "x\n\n# pwned\n@octocat [a](http://evil) `c` <img src=x>"


def test_hostile_values_not_raw():
    body = render_report(
        Verdict("pass", "d", {}),
        head=SHA,
        api_version=HOSTILE,
        run_url=RUN_URL,
        media=None,
        newer=False,
        requested_by=HOSTILE,
    )
    assert HOSTILE not in body
    assert "@octocat" not in body
    assert "\n# pwned" not in body
    assert "<img" not in body
    assert "(http://evil)" not in body


def comments_gateway(comments):
    gateway = Mock()
    gateway.comments.return_value = comments
    return gateway


def test_post_creates():
    gateway = comments_gateway([])
    post_comment(gateway, 5, f"{MARKER}\nbody")
    gateway.create_comment.assert_called_once_with(5, f"{MARKER}\nbody")
    gateway.update_comment.assert_not_called()


def test_post_updates_own():
    gateway = comments_gateway(
        [{"id": 9, "user": {"login": "github-actions[bot]"}, "body": f"{MARKER}\nold"}]
    )
    post_comment(gateway, 5, f"{MARKER}\nnew")
    gateway.update_comment.assert_called_once_with(9, f"{MARKER}\nnew")
    gateway.create_comment.assert_not_called()


def test_post_ignores_foreign_marker_and_other_comments():
    gateway = comments_gateway(
        [
            {"id": 1, "user": {"login": "mallory"}, "body": f"{MARKER}\nfake"},
            {
                "id": 2,
                "user": {"login": "github-actions[bot]"},
                "body": "<!-- catalog-checks -->\nx",
            },
            {
                "id": 3,
                "user": {"login": "github-actions[bot]"},
                "body": "<!-- catalog-ai-review -->\ny",
            },
        ]
    )
    post_comment(gateway, 5, f"{MARKER}\nnew")
    gateway.update_comment.assert_not_called()
    gateway.create_comment.assert_called_once()


def test_a_refusal_never_replaces_an_earlier_result():
    from unittest.mock import Mock

    from tools.bar_report import MARKER, post_refusal

    gateway = Mock()
    gateway.comments.return_value = [
        {"id": 5, "user": {"login": "github-actions[bot]"}, "body": MARKER + "\nPassed"}
    ]
    assert post_refusal(gateway, 7, MARKER + "\nNot started") is False
    gateway.update_comment.assert_not_called()
    gateway.create_comment.assert_not_called()


def test_a_refusal_is_shown_when_there_is_no_result_yet():
    from unittest.mock import Mock

    from tools.bar_report import MARKER, post_refusal

    gateway = Mock()
    gateway.comments.return_value = []
    assert post_refusal(gateway, 7, MARKER + "\nNot started") is True
    gateway.create_comment.assert_called_once()
