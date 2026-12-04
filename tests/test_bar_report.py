"""The verdict of a real-bar run, the bar comment, retired checks and publication."""

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
import yaml

HEAD, RUN, ATT, JOB = "c" * 40, 8801, 1, "failure"
APP = "app.zzq.merge"
PKG = "5" * 64
H = "e" * 64
NOT_RUN = "The check on the real bar was not run because of the test stand; the moderator decides."


def req() -> dict:
    return {
        "head_sha": HEAD,
        "run_id": RUN,
        "run_attempt": ATT,
        "app_id": APP,
        "version": "2.0.1",
        "package_sha256": PKG,
    }


def good() -> dict:
    return {
        **req(),
        "status": "pass",
        "cleanup": "pass",
        "launch": "accepted",
        "observed_seconds": 60,
        "script_seen": True,
        "log_complete": True,
        "runtime_errors": [],
        "artifacts": {"app.log": H, "front.png": H, "back.png": H},
        "firmware": {"target": "f21", "version": "1.2.3", "sha256": H},
    }


def run_merge(tmp_path, evidence, *, job="success", request=None):
    """The verdict of `bar_verdict` for a request and an evidence file written into tmp_path."""
    from tools.bar_report import bar_verdict

    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request or req()))
    ev = tmp_path / "evidence.json"
    if isinstance(evidence, (dict, list)):
        ev.write_text(json.dumps(evidence))
    elif isinstance(evidence, str):
        ev.write_text(evidence)
    return bar_verdict(request_path, ev, HEAD, RUN, ATT, job)


def assert_not_run(verdict):
    assert verdict.kind == "stand" and verdict.observed is None
    assert verdict.detail.startswith(NOT_RUN) and "Traceback" not in verdict.detail


def assert_app_fail(verdict):
    assert verdict.kind == "fail" and verdict.observed is None
    assert verdict.detail.strip()
    return verdict


def test_full_pass(tmp_path):
    ev = good()
    verdict = run_merge(tmp_path, ev)
    assert verdict.kind == "pass" and verdict.observed == ev and verdict.detail == ""


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(runtime_errors=["js_exception"]),
        lambda e: e.update(runtime_errors=["bar_crash_or_restart"]),
        lambda e: e.update(
            status="fail", error={"step": "observe", "kind": "script_not_seen"}
        ),
        lambda e: e.update(
            status="fail",
            error={"step": "stage", "type": "DeviceError", "http_status": 400},
        ),
        lambda e: e.update(
            status="fail",
            error={"step": "install", "type": "DeviceError", "http_status": 422},
        ),
        lambda e: e.update(
            status="fail",
            error={
                "step": "list",
                "type": "ObservationError",
                "kind": "installed_version_mismatch",
            },
        ),
        lambda e: e.update(
            status="fail",
            observed_seconds=23,
            error={"step": "observe", "kind": "bar_rebooted"},
        ),
    ],
)
def test_application_faults_block(tmp_path, mutate):
    ev = good()
    mutate(ev)
    ev["status"] = "fail"
    ev.setdefault("error", {})
    if "error" in ev and not ev["error"]:
        del ev["error"]
    check = assert_app_fail(run_merge(tmp_path, ev, job="failure"))
    assert check.detail.startswith("Failed on the real bar: ")


def test_app_fault_not_hidden_by_job_failure_or_success(tmp_path):
    ev = {**good(), "status": "fail", "runtime_errors": ["js_exception"]}
    for job in ("failure", "success"):
        assert_app_fail(run_merge(tmp_path, ev, job=job))


def test_app_fault_wins_over_stand_error(tmp_path):
    ev = {
        **good(),
        "status": "fail",
        "runtime_errors": ["js_exception"],
        "error": {"step": "observe", "kind": "uart_unavailable"},
    }
    assert_app_fail(run_merge(tmp_path, ev, job="failure"))


def test_detail_has_no_secret(tmp_path):
    ev = {
        **good(),
        "status": "fail",
        "runtime_errors": ["js_exception"],
        "error": {
            "step": "stage",
            "type": "DeviceError",
            "http_status": 400,
            "message": "token=SECRET-ZQ-TOKEN Authorization: Bearer SECRET-ZQ-TOKEN",
        },
    }
    check = assert_app_fail(run_merge(tmp_path, ev))
    assert "SECRET-ZQ-TOKEN" not in check.detail


@pytest.mark.parametrize("evidence", [None, "not json {", "[1, 2]", '"text"', "null"])
def test_unreadable_evidence_is_not_run(tmp_path, evidence):
    assert_not_run(run_merge(tmp_path, evidence))


def test_foreign_result_is_not_run(tmp_path):
    for field, value in [
        ("package_sha256", "0" * 64),
        ("run_id", RUN + 5),
        ("head_sha", "d" * 40),
        ("app_id", "app.other.x"),
        ("version", "9.9.9"),
        ("run_attempt", 7),
    ]:
        ev = {**good(), field: value}
        assert_not_run(run_merge(tmp_path, ev))
        ev = {
            **good(),
            field: value,
            "status": "fail",
            "runtime_errors": ["js_exception"],
        }
        assert_not_run(run_merge(tmp_path, ev))


@pytest.mark.parametrize("job", ["cancelled", "skipped"])
def test_cancelled_or_skipped_job(tmp_path, job):
    assert_not_run(run_merge(tmp_path, good(), job=job))
    assert_not_run(
        run_merge(
            tmp_path,
            {**good(), "status": "fail", "runtime_errors": ["js_exception"]},
            job=job,
        )
    )


def test_plain_string_error(tmp_path):
    ev = {**good(), "status": "fail", "error": "BAR check could not complete (x)"}
    assert_not_run(run_merge(tmp_path, ev))


@pytest.mark.parametrize(
    "kind",
    [
        "uart_unavailable",
        "serial_log_lost",
        "serial_log_flood",
        "serial_line_too_long",
        "application_log_flood",
        "wifi_reconnected",
        "invalid_serial_log",
    ],
)
def test_stand_error_kinds(tmp_path, kind):
    ev = {**good(), "status": "fail", "error": {"step": "observe", "kind": kind}}
    assert_not_run(run_merge(tmp_path, ev))


def test_cleanup_failure_alone(tmp_path):
    assert_not_run(run_merge(tmp_path, {**good(), "cleanup": "fail"}))


@pytest.mark.parametrize(
    "step", ["prepare", "screenshot_front", "screenshot_back", "cleanup"]
)
def test_stand_steps(tmp_path, step):
    ev = {
        **good(),
        "status": "fail",
        "error": {"step": step, "type": "DeviceError", "http_status": 400},
    }
    assert_not_run(run_merge(tmp_path, ev))


@pytest.mark.parametrize("step", ["stage", "install"])
@pytest.mark.parametrize("status", [0, 500, 503])
def test_device_error_non_4xx(tmp_path, step, status):
    ev = {
        **good(),
        "status": "fail",
        "error": {"step": step, "type": "DeviceError", "http_status": status},
    }
    assert_not_run(run_merge(tmp_path, ev))


def test_unsure_failure(tmp_path):
    ev = {**good(), "status": "fail", "error": {"step": "launch", "type": "KeyError"}}
    assert_not_run(run_merge(tmp_path, ev))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(observed_seconds=59),
        lambda e: e.update(script_seen=False),
        lambda e: e.update(artifacts={"app.log": H}),
        lambda e: e.update(firmware={"target": "f99", "version": "1.2.3", "sha256": H}),
    ],
)
def test_incomplete_pass_is_never_pass(tmp_path, mutate):
    ev = good()
    mutate(ev)
    assert run_merge(tmp_path, ev).kind != "pass"


# ---- retired checks ---------------------------------------------------------


def test_the_real_bar_checks_are_retired():
    from tools.check_registry import REGISTRY, RETIRED, STAGES

    assert {"bar_smoke", "bar_unavailable"} <= RETIRED
    assert "bar_smoke" not in REGISTRY and "bar_unavailable" not in REGISTRY
    assert "device" not in STAGES


@pytest.mark.parametrize(
    ("document", "status"),
    [
        ({"status": "pass", "checks": [{"id": "bar_smoke", "result": "pass"}]}, "pass"),
        (
            {"status": "pass", "checks": [{"id": "bar_unavailable", "result": "not_run"}]},
            "pass",
        ),
        ({"status": "fail", "checks": [{"id": "bar_smoke", "result": "fail"}]}, "fail"),
    ],
)
def test_results_recorded_with_the_bar_check_are_still_read(tmp_path, document, status):
    from tools.pipeline_report import read_extra, read_results

    path = tmp_path / "results.json"
    path.write_text(json.dumps({**document, "skipped": ["device"]}))
    assert read_results(path) == []
    assert read_extra(path)["skipped"] == []


def test_a_retired_fail_does_not_excuse_other_inconsistencies(tmp_path):
    from tools.pipeline_report import read_results

    path = tmp_path / "results.json"
    path.write_text(json.dumps({"status": "fail", "checks": []}))
    with pytest.raises(ValueError, match="Inconsistent"):
        read_results(path)


def test_the_comment_of_the_checks_has_no_physical_bar_stage():
    from tools.lib_comment import render_checks

    text = "\n".join(render_checks([]))
    assert "Physical BAR" not in text


# ---- publication ------------------------------------------------------------


def make_build(tmp_path: Path, make_png):
    build_dir = tmp_path / "build_dir"
    (build_dir / "media").mkdir(parents=True)
    original = {
        "sourcecode": {
            "type": "git",
            "location": {
                "origin": "https://github.com/owner/clock",
                "commit_sha": "a" * 40,
            },
        },
        "category": "clocks",
        "short_description": "A small clock for the bar",
        "description": "A small clock for the BUSY Bar that shows the time and the date.",
        "changelog": "Initial release",
        "screenshots": ["screen.png"],
    }
    appmeta = {
        "format_version": 1,
        "id": "app.busy.clock",
        "name": "Clock",
        "version": "1.0.0",
        "api_version": "27.14.0",
    }
    resolved = {
        **original,
        "screenshots": ["screenshot-1.png"],
        "appmeta": appmeta,
        "toolchain": "0.2.1",
    }
    (build_dir / "manifest.resolved.json").write_text(json.dumps(resolved))
    (build_dir / "sources.tar.gz").write_bytes(b"sources")
    (build_dir / "media" / "screenshot-1.png").write_bytes(make_png(72, 16))
    with tarfile.open(
        build_dir / "package.tgz", "w:gz", format=tarfile.USTAR_FORMAT
    ) as tar:
        for name, content in {
            "app.busy.clock/appmeta/manifest.json": json.dumps(appmeta).encode(),
            "app.busy.clock/scripts/main.js": b"// test",
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    manifest = tmp_path / "manifest.yml"
    manifest.write_text(yaml.safe_dump(original))
    return build_dir, manifest


def bar_block(build_dir: Path, sha: str | None = None) -> dict:
    return {
        "app_id": "app.busy.clock",
        "version": "1.0.0",
        "head_sha": "b" * 40,
        "run_id": 9,
        "run_attempt": 1,
        "package_sha256": sha
        or hashlib.sha256((build_dir / "package.tgz").read_bytes()).hexdigest(),
        "status": "pass",
        "cleanup": "pass",
        "launch": "accepted",
        "observed_seconds": 60,
        "script_seen": True,
        "log_complete": True,
        "runtime_errors": [],
        "artifacts": {"app.log": "d" * 64, "front.png": "e" * 64, "back.png": "f" * 64},
        "firmware": {"version": "1.4.1", "target": "f22", "sha256": "f" * 64},
    }


def publish(tmp_path, build_dir, manifest, results_obj, name="o"):
    from tools.lib_publication_data import prepare_publication

    results = tmp_path / f"results-{name}.json"
    results.write_text(json.dumps(results_obj))
    return prepare_publication(
        build_dir,
        results,
        manifest,
        tmp_path / name,
        7,
        "b" * 40,
        "c" * 40,
        "reviewer",
        "app.busy.clock",
    )


def test_publication_without_bar(tmp_path, make_png):
    build_dir, manifest = make_build(tmp_path, make_png)
    data = publish(tmp_path, build_dir, manifest, {"status": "pass", "checks": []})
    assert data["alias"] == "app.busy.clock"


def test_publication_with_bound_bar(tmp_path, make_png):
    build_dir, manifest = make_build(tmp_path, make_png)
    data = publish(
        tmp_path,
        build_dir,
        manifest,
        {"status": "pass", "checks": [], "bar": bar_block(build_dir)},
    )
    assert data["alias"] == "app.busy.clock"


def test_publication_rejects_foreign_bar(tmp_path, make_png):
    build_dir, manifest = make_build(tmp_path, make_png)
    with pytest.raises(ValueError):
        publish(
            tmp_path,
            build_dir,
            manifest,
            {"status": "pass", "checks": [], "bar": bar_block(build_dir, "0" * 64)},
        )


@pytest.mark.parametrize("checks", [
    [{"id": "bar_smoke", "result": "pass"}],
    [{"id": "bar_unavailable", "result": "not_run"}],
])
def test_publication_of_a_pr_checked_with_the_bar_check(tmp_path, make_png, checks):
    """Results written when the bar was part of the pipeline still publish."""
    build_dir, manifest = make_build(tmp_path, make_png)
    data = publish(
        tmp_path,
        build_dir,
        manifest,
        {"status": "pass", "checks": checks, "skipped": ["device"]},
    )
    assert data["alias"] == "app.busy.clock"


def test_read_results_without_bar_check(tmp_path):
    from tools.pipeline_report import read_results

    path = tmp_path / "results.json"
    path.write_text(
        '{"status":"pass","checks":[{"id":"category_alias","result":"pass"}],"skipped":[]}'
    )
    assert read_results(path) == [
        {"id": "category_alias", "result": "pass", "detail": ""}
    ]
    path.write_text('{"status":"pass","checks":[]}')
    assert read_results(path) == []


@pytest.mark.parametrize("status", [401, 403, 404, 408, 409, 423, 429])
@pytest.mark.parametrize("step", ["stage", "install"])
def test_stand_like_device_answers_are_not_the_authors(tmp_path, step, status):
    """408 is a slow upload, 409/423 a busy stand: only a refused package is the app's."""
    ev = {
        **good(),
        "status": "fail",
        "error": {"step": step, "type": "DeviceError", "http_status": status},
    }
    assert_not_run(run_merge(tmp_path, ev))


@pytest.mark.parametrize(
    "error",
    [
        {"step": "list", "type": "ValueError"},
        {"step": "observe", "kind": "script_not_seen"},
        {"step": "observe", "kind": "bar_rebooted"},
        {"step": "observe", "kind": "bar_identity_changed"},
        {"step": "observe", "kind": "serial_log_silent"},
        {"step": "observe", "kind": "application_log_flood"},
    ],
)
def test_unsure_or_stand_kinds_are_not_run(tmp_path, error):
    """Without a launch (or with a swapped bar, a silent logger) nothing is the author's."""
    ev = {**good(), "status": "fail", "error": error}
    if error.get("kind") in ("script_not_seen", "bar_rebooted"):
        ev["launch"] = "not_run"
    assert_not_run(run_merge(tmp_path, ev))


def test_restart_before_the_script_ran_is_not_the_apps(tmp_path):
    """A reboot line in the log counts against the app only after its script was seen."""
    ev = {
        **good(),
        "status": "fail",
        "script_seen": False,
        "runtime_errors": ["bar_crash_or_restart"],
    }
    assert_not_run(run_merge(tmp_path, ev))


def test_malformed_fields_never_crash_or_fail(tmp_path):
    """Broken types are "unsure": not_run, and the report still gets written."""
    for ev in (
        {**good(), "status": "fail", "runtime_errors": [[1]]},
        {**good(), "status": "fail", "runtime_errors": [{}], "error": {"step": []}},
        {
            **good(),
            "status": "fail",
            "error": {"step": "stage", "type": "DeviceError", "http_status": [400]},
        },
        {**good(), "status": "fail", "runtime_errors": "js_exception"},
    ):
        assert_not_run(run_merge(tmp_path, ev))


def test_application_fault_directly():
    from tools.bar import application_fault

    assert application_fault(
        {"launch": "accepted", "script_seen": True, "runtime_errors": ["js_exception"]}
    )
    assert application_fault(
        {"launch": "accepted", "error": {"kind": "script_not_seen"}}
    )
    assert (
        application_fault({"launch": "accepted", "error": {"kind": "uart_unavailable"}})
        is None
    )
    assert application_fault({}) is None
    assert (
        application_fault({"error": "BAR check could not complete (ValueError)"})
        is None
    )


