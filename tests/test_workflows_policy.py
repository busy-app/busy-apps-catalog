"""Security checks for catalog GitHub Actions workflow definitions."""

import re
from pathlib import Path

import yaml


def test_workflow_permissions_and_action_pins() -> None:
    """
    Enforce minimal workflow defaults and immutable third-party actions.

    Validation jobs may only request repository read access and no secrets.
    """
    directory = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    workflows = list(directory.glob("*.yml"))
    assert workflows
    for path in workflows:
        text = path.read_text()
        workflow = yaml.load(text, Loader=yaml.BaseLoader)
        assert workflow["permissions"] == {}
        assert "pull_request_target" not in text
        assert "CATALOG_CI_TOKEN" not in text or path.name in {
            "publish.yml",
            "review.yml",
        }
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if "uses" in step:
                    assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", step["uses"])
                if step.get("uses", "").startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") == "false"
        if path.name == "validate.yml":
            assert "secrets." not in text
            expected = {
                "scope": {"contents": "read", "pull-requests": "read"},
                "manifest": {"contents": "read"},
                "tests": {"contents": "read"},
                "completed": {},
            }
            assert set(workflow["jobs"]) == set(expected)
            for name, job in workflow["jobs"].items():
                assert job.get("permissions", {}) == expected[name]
            scope_steps = workflow["jobs"]["scope"]["steps"]
            token_steps = [
                step for step in scope_steps if "GITHUB_TOKEN" in step.get("env", {})
            ]
            assert len(token_steps) == 1 and token_steps[0]["id"] == "labels"
            selector = next(step for step in scope_steps if step.get("id") == "select")
            assert "GITHUB_TOKEN" not in selector.get("env", {})
        if path.name == "pipeline.yml":
            assert workflow["jobs"]["build"]["permissions"] == {}
            assert "secrets." not in str(workflow["jobs"]["build"])
            assert workflow["jobs"]["report"]["permissions"]["checks"] == "write"
            assert workflow["jobs"]["report"]["permissions"]["pull-requests"] == "write"
        if path.name == "publish.yml":
            jobs = workflow["jobs"]
            assert "secrets." not in str(jobs["discover"])
            assert "secrets." not in str(jobs["report"])
            assert "CATALOG_CI_TOKEN" in str(jobs["publish"])
            assert "needs: discover" in text
            assert "--results checked/results.json" in text


def test_review_is_manual_authorized_and_keeps_secrets_out_of_discovery() -> None:
    """Only people with write access start it; only the last job holds the token."""
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "review.yml"
    text = path.read_text()
    workflow = yaml.load(text, Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    jobs = workflow["jobs"]
    assert jobs["authorize"]["if"] == "github.ref == 'refs/heads/main'"
    assert "tools.authorize" in str(jobs["authorize"])
    assert jobs["discover"]["needs"] == "authorize"
    assert jobs["review"]["needs"] == "discover"
    for name in ("authorize", "discover"):
        assert "secrets." not in str(jobs[name]), name
    assert "secrets.CATALOG_CI_TOKEN" in str(jobs["review"])
    assert jobs["review"]["permissions"]["pull-requests"] == "write"
    # The author's code is only read as data: nothing is built or executed here.
    assert "pnpm" not in text and "node " not in text
    assert "pull-requests: write" not in str(jobs["discover"]["permissions"])


def test_publish_can_be_dispatched_for_a_merge_on_main() -> None:
    """Allow republishing a merged PR, only from main and for a named commit."""
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"
    text = path.read_text()
    workflow = yaml.load(text, Loader=yaml.BaseLoader)
    dispatch = workflow["on"]["workflow_dispatch"]["inputs"]["merge_sha"]
    assert dispatch["required"] == "true"
    assert workflow["jobs"]["discover"]["if"] == "github.ref == 'refs/heads/main'"
    assert "inputs.merge_sha || github.sha" in text


def test_validate_runs_trusted_tools_and_tests_only_for_maintenance() -> None:
    """
    Check out the merge commit for scope and manifest, never the author's head.

    The workflow and tools/ then come from one commit; tests run only for
    maintenance pull requests, which are the ones that change the tools.
    """
    path = (
        Path(__file__).resolve().parents[1] / ".github" / "workflows" / "validate.yml"
    )
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    for name in ("scope", "manifest"):
        for step in workflow["jobs"][name]["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert "ref" not in step.get("with", {}), name
    tests = workflow["jobs"]["tests"]
    assert tests["needs"] == "scope"
    assert tests["if"] == "needs.scope.outputs.maintenance == 'true'"
    completed = workflow["jobs"]["completed"]["steps"][0]["run"]
    assert '"$MAINTENANCE" != true && "$TESTS" == skipped' in completed


def test_pipeline_runs_on_any_validate_outcome_and_always_reports() -> None:
    """Scope and manifest errors need a comment, so no job may depend on validate success."""
    directory = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    workflow = yaml.load(
        (directory / "pipeline.yml").read_text(), Loader=yaml.BaseLoader
    )
    jobs = workflow["jobs"]
    assert "conclusion" not in jobs["prepare"]["if"]
    assert "always()" in jobs["report"]["if"]
    assert set(jobs["report"]["needs"]) == {"prepare", "build", "check"}
    for name in ("prepare", "check", "report"):
        checkout = next(
            step
            for step in jobs[name]["steps"]
            if "actions/checkout" in step.get("uses", "")
        )
        expected = "${{ github.event.repository.default_branch }}"
        if name != "report":
            expected = "${{ github.event_name == 'workflow_dispatch' && github.sha || github.event.repository.default_branch }}"
        assert checkout["with"]["ref"] == expected
    assert "early" in jobs["build"]["if"] and "early" in jobs["check"]["if"]


def test_pipeline_branch_previews_cannot_authorize_publication() -> None:
    """Manual previews use pinned tools and cannot write checks or approved results."""
    path = (
        Path(__file__).resolve().parents[1] / ".github" / "workflows" / "pipeline.yml"
    )
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    jobs = workflow["jobs"]
    default_branch = (
        "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
    )
    for job in jobs.values():
        if "write" in job.get("permissions", {}).values():
            assert default_branch in job["if"]
    preview = jobs["preview-report"]
    assert "github.event_name == 'workflow_dispatch'" in preview["if"]
    assert default_branch.replace(" == ", " != ", 1) in preview["if"]
    assert preview["permissions"] == {"contents": "read"}
    assert "GITHUB_TOKEN" not in str(preview) and "secrets." not in str(preview)
    checkout = next(
        step for step in preview["steps"] if "actions/checkout@" in step.get("uses", "")
    )
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    uploads = [
        step
        for step in preview["steps"]
        if "actions/upload-artifact@" in step.get("uses", "")
    ]
    assert len(uploads) == 1
    assert uploads[0]["with"]["name"].startswith("preview-results-")
    assert uploads[0]["if"] == "always()"
    assert "BusyBarTest" not in path.read_text()  # the real bar check is bar.yml
    assert "bar" not in jobs and "bar-watchdog" not in jobs


def test_no_bare_exceptions_on_author_data() -> None:
    """Author data errors must be `CheckError`s, which the report turns into a fix."""
    tools = Path(__file__).resolve().parents[1] / "tools"
    # Internal preconditions, not author data: a jump to a local CheckError handler
    # and a checkout path that must not exist.
    allowed = {
        "raise ValueError",
        'raise ValueError("Checkout destination already exists")',
    }
    for name in ("pipeline_prepare", "pipeline_build", "lib_fetch", "lib_build"):
        for line in (tools / f"{name}.py").read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith(("raise ValueError", "raise KeyError")):
                assert name == "lib_fetch" and stripped in allowed, (name, stripped)


def test_every_job_that_runs_the_tools_installs_their_requirements() -> None:
    """
    A tool that imports `lib_http` needs httpx2, which the runner image does not have.

    Only the scope job of validate.yml runs tools that use the standard library alone.
    """
    directory = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for path in sorted(directory.glob("*.yml")):
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        for name, job in workflow["jobs"].items():
            text = str(job.get("steps", []))
            if "python -m tools." not in text and "from tools." not in text:
                continue
            if (path.name, name) == ("validate.yml", "scope"):
                continue
            assert "tools/requirements.txt" in text, (path.name, name)


def test_publish_removal_job_is_the_only_other_holder_of_the_token() -> None:
    """Removing an app needs the CI token; discovery and the comment must not get it."""
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    jobs = workflow["jobs"]
    assert "secrets.CATALOG_CI_TOKEN" in str(jobs["remove"])
    assert jobs["remove"]["permissions"] == {"contents": "read"}
    assert jobs["remove"]["needs"] == "discover"
    assert "kind == 'remove'" in jobs["remove"]["if"]
    assert "kind == 'publish'" in jobs["publish"]["if"]
    for name in ("discover", "report"):
        assert "secrets." not in str(jobs[name]), name
    assert set(jobs["report"]["needs"]) == {"discover", "publish", "remove"}


def test_publish_reports_a_failure_but_not_a_cancellation() -> None:
    """The report runs on success or failure of publish/remove, with the failure file."""
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    condition = workflow["jobs"]["report"]["if"]
    for result in (
        "needs.publish.result == 'success'",
        "needs.publish.result == 'failure'",
        "needs.remove.result == 'failure'",
    ):
        assert result in condition
    assert "cancelled" not in condition
    name = "failure-${{ github.sha }}-${{ github.run_attempt }}"
    for job in ("publish", "remove"):
        kept = [
            step
            for step in workflow["jobs"][job]["steps"]
            if step.get("with", {}).get("name") == name
        ]
        assert len(kept) == 1 and kept[0]["if"] == "failure()"
    fetched = [
        step
        for step in workflow["jobs"]["report"]["steps"]
        if step.get("with", {}).get("name") == name
    ]
    assert len(fetched) == 1 and fetched[0]["continue-on-error"] == "true"


def test_access_secrets_only_in_steps_that_call_the_backend() -> None:
    """
    The Cloudflare Access token is in the step that runs a backend tool, nowhere wider.

    Not in a build, not in discovery or report jobs, not at workflow or job level, and
    never through `secrets: inherit` or a reusable workflow.
    """
    allowed = {
        "pipeline.yml": {"prepare", "check"},
        "publish.yml": {"publish", "remove"},
        "review.yml": {"review"},
        "e2e.yml": {"e2e"},
    }
    commands = (
        "tools.pipeline_prepare",
        "tools.pipeline_check",
        "tools.publish_upload",
        "tools.publish_remove",
        "tools.review_cli",
        "make e2e",
    )
    directory = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for path in directory.glob("*.yml"):
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        assert "CF_ACCESS" not in str(workflow.get("env", "")), path.name
        for name, job in workflow["jobs"].items():
            assert "secrets" not in job and "uses" not in job, (path.name, name)
            assert "CF_ACCESS" not in str(job.get("env", "")), (path.name, name)
            holders = [
                step for step in job.get("steps", []) if "CF_ACCESS" in str(step)
            ]
            if not holders:
                continue
            assert name in allowed.get(path.name, set()), (path.name, name)
            for step in holders:
                env = step.get("env", {})
                assert (
                    env.get("CF_ACCESS_CLIENT_ID")
                    == "${{ secrets.CF_ACCESS_CLIENT_ID }}"
                )
                assert (
                    env.get("CF_ACCESS_CLIENT_SECRET")
                    == "${{ secrets.CF_ACCESS_CLIENT_SECRET }}"
                )
                assert any(command in step.get("run", "") for command in commands), (
                    path.name,
                    name,
                    step.get("name"),
                )


def bar_workflow() -> tuple[str, dict]:
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "bar.yml"
    text = path.read_text()
    return text, yaml.load(text, Loader=yaml.BaseLoader)


def test_bar_is_manual_authorized_and_has_both_time_limits() -> None:
    """Only people with write access start it, from main; a queued bar is cancelled."""
    from tools.bar_watchdog import BAR_QUEUE_TIMEOUT

    text, workflow = bar_workflow()
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {}
    assert workflow["concurrency"]["cancel-in-progress"] == "false"
    assert "catalog-bar-${{ inputs.pr_number }}" in workflow["concurrency"]["group"]
    jobs = workflow["jobs"]
    assert jobs["authorize"]["if"] == "github.ref == 'refs/heads/main'"
    assert "tools.authorize" in str(jobs["authorize"])
    assert jobs["discover"]["needs"] == "authorize"
    assert jobs["bar"]["needs"] == "discover" and jobs["bar"]["runs-on"] == "BusyBarTest"
    assert jobs["bar"]["timeout-minutes"] == "20"
    assert jobs["bar"]["permissions"] == {}
    watchdog = jobs["bar-watchdog"]
    assert int(watchdog["timeout-minutes"]) * 60 > BAR_QUEUE_TIMEOUT
    assert watchdog["permissions"] == {"actions": "write", "contents": "read"}
    wd_text = str(watchdog)
    assert "secrets." not in wd_text and "head_sha" not in wd_text
    checkout = next(s for s in watchdog["steps"] if "checkout" in s.get("uses", ""))
    assert checkout["with"]["persist-credentials"] == "false"
    assert "secrets." not in text


def test_bar_only_the_report_writes_and_only_the_watchdog_cancels() -> None:
    """Minimal rights: the bar and discover write nothing; the comment is the report's."""
    _, workflow = bar_workflow()
    jobs = workflow["jobs"]
    assert jobs["report"]["permissions"] == {"contents": "read", "pull-requests": "write"}
    for name, job in jobs.items():
        permissions = job.get("permissions", {})
        if name != "report":
            assert "pull-requests" not in permissions or permissions["pull-requests"] == "read", name
        if name != "bar-watchdog":
            assert "actions" not in permissions or permissions["actions"] == "read", name
    report = jobs["report"]
    assert "always()" in report["if"] and set(report["needs"]) == {"discover", "bar"}
    # The bar runs trusted tools from the artifact of this run, never anything of the PR.
    assert "pull_request" not in str(jobs["bar"]).replace("pull_request_number", "")


def test_the_manual_workflows_share_one_authorize_script() -> None:
    directory = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for name in ("bar.yml", "review.yml"):
        text = (directory / name).read_text()
        assert "python -m tools.authorize" in text and "collaborators/" not in text, name


def test_publish_reports_a_failed_discovery_once_the_pr_is_known() -> None:
    """A discover failure is commented in the PR when pr_number was exported; cancelled is silent."""
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    discover, report = workflow["jobs"]["discover"], workflow["jobs"]["report"]
    assert {"pr_number", "merge_sha", "failure", "quiet"} <= set(discover["outputs"])
    condition = " ".join(report["if"].split())
    assert "always()" in condition
    assert (
        "needs.discover.result == 'failure' && needs.discover.outputs.pr_number != '' "
        "&& needs.discover.outputs.quiet != 'true'" in condition
    )
    assert "cancelled" not in condition
    assert "discover" in report["needs"]
    step = next(
        s for s in report["steps"] if s.get("name") == "Update publication confirmation"
    )
    assert "--failed discover" in step["run"] and '--reason "$REASON"' in step["run"]
    assert "secrets." not in str(report)
