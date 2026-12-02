"""Find the pipeline run that checked exactly one commit: one path for publication and review."""

from collections.abc import Mapping
from typing import Protocol

from tools.lib_github import GitHubError, paged
from tools.lib_merge import build_artifact_name

PIPELINE_PATH = ".github/workflows/pipeline.yml"
EVENTS = {"workflow_run", "workflow_dispatch"}
GONE = {404, 410}
NOT_FOUND = "No successful run with approved artifacts"


class RunSource(Protocol):
    """The part of the GitHub gateway this module reads with."""

    def _request(
        self, method: str, path: str, body: Mapping[str, object] | None = None
    ) -> object:
        """GET a fixed repository API path and parse the JSON answer."""


def trusted_run(run: Mapping[str, object]) -> bool:
    """
    Whether a run may carry approved artifacts: ours, successful and not from a PR or a branch.

    `path` is checked here because the artifact lookup does not say which workflow made
    the run.
    """
    return (
        run.get("path") == PIPELINE_PATH
        and run.get("event") in EVENTS
        and (
            run.get("event") != "workflow_dispatch" or run.get("head_branch") == "main"
        )
        and run.get("conclusion") == "success"
        and type(run.get("id")) is int
    )


def candidate(gateway: RunSource, run: Mapping[str, object], sha: str):
    """`(run_number, run_attempt, run_id, build name)` if the run holds both live artifacts."""
    if not trusted_run(run):
        return None
    try:
        listed = paged(gateway, f"actions/runs/{run['id']}/artifacts", "artifacts")
    except GitHubError as error:
        if error.status in GONE:
            return None  # the run was deleted after it was found
        raise
    names = {item.get("name") for item in listed if item.get("expired") is False}
    build = build_artifact_name(names, sha)
    if build is None or f"results-{sha}" not in names:
        return None
    number, attempt = run.get("run_number"), run.get("run_attempt")
    if type(number) is not int or type(attempt) is not int:
        raise ValueError("Missing pipeline run ordering")
    return number, attempt, run["id"], build


def pick(found: list[tuple]) -> tuple[int, str]:
    """The newest candidate; two with the same ordering are an error."""
    if not found:
        raise ValueError(NOT_FOUND)
    found.sort(reverse=True)
    if len(found) > 1 and found[0][:2] == found[1][:2]:
        raise ValueError("Ambiguous pipeline run ordering")
    return found[0][2], found[0][3]


def by_artifact_name(gateway: RunSource, sha: str) -> list[tuple]:
    """Candidates among the runs that hold a live artifact `results-<sha>`."""
    runs: dict[int, Mapping[str, object]] = {}
    for artifact in paged(
        gateway, f"actions/artifacts?name=results-{sha}", "artifacts"
    ):
        origin = artifact.get("workflow_run")
        run_id = origin.get("id") if isinstance(origin, dict) else None
        if (
            artifact.get("expired") is not False
            or type(run_id) is not int
            or run_id in runs
        ):
            continue
        try:
            run = gateway._request("GET", f"actions/runs/{run_id}")
        except GitHubError as error:
            if error.status not in GONE:
                raise  # a server fault is not "no run": the caller must not advise a restart
            continue  # a deleted run is not a candidate; the others still count
        if isinstance(run, dict):
            runs[run_id] = run
    found = [candidate(gateway, run, sha) for run in runs.values()]
    return [item for item in found if item is not None]


def find_pipeline_run(gateway: RunSource, head_sha: str) -> tuple[int, str]:
    """
    The id and build artifact name of the newest trusted pipeline run that checked `head_sha`.

    Looked up only by the artifact name `results-<sha>`: no artifact or no trusted run behind
    it is `NOT_FOUND`, and a maintainer restarts the checks by hand.
    """
    return pick(by_artifact_name(gateway, head_sha))
