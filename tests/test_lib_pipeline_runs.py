"""Tests for the shared pipeline run lookup."""

import pytest

from tools.lib_github import GitHubError

SHA = "a" * 40
PIPELINE = ".github/workflows/pipeline.yml"


def run(rid, number=1, attempt=1, **over):
    data = {
        "id": rid,
        "path": PIPELINE,
        "event": "workflow_run",
        "head_branch": "main",
        "conclusion": "success",
        "run_number": number,
        "run_attempt": attempt,
    }
    data.update(over)
    return data


def names(sha=SHA, build="build", expired=False):
    return [
        {"name": f"results-{sha}", "expired": expired},
        {"name": f"{build}-{sha}", "expired": expired},
    ]


class Fake:
    """GitHub answers from tables; records every requested path."""

    def __init__(self, runs, artifacts, by_name=None, broken=None):
        self.runs = {r["id"]: r for r in runs}
        self.artifacts = artifacts
        self.broken = broken or {}
        self.by_name = by_name if by_name is not None else [r["id"] for r in runs]
        self.paths: list[str] = []

    def _request(self, method, path):
        assert method == "GET"
        assert "status=" not in path, path
        self.paths.append(path)
        base = path.split("?")[0]
        if base == "actions/artifacts":
            if "page=1" not in path and "page=" in path:
                return {"total_count": 0, "artifacts": []}
            return {
                "total_count": len(self.by_name),
                "artifacts": [
                    {
                        "id": i,
                        "name": f"results-{SHA}",
                        "expired": False,
                        "workflow_run": {
                            "id": rid,
                            "head_branch": "main",
                            "head_sha": "m" * 40,
                        },
                    }
                    for i, rid in enumerate(self.by_name, 1)
                ],
            }
        assert not base.startswith("actions/workflows"), "the run list is never read"
        parts = base.split("/")
        if parts[:2] == ["actions", "runs"]:
            rid = int(parts[2])
            if len(parts) == 3:
                if rid in self.broken:
                    raise GitHubError(self.broken[rid])
                return self.runs[rid]
            if "page=1" in path or "page=" not in path:
                return {"artifacts": self.artifacts[rid]}
            return {"artifacts": []}
        raise AssertionError(path)


def find(fake):
    from tools.lib_pipeline_runs import find_pipeline_run

    return find_pipeline_run(fake, SHA)


def test_by_name_lookup_finds_run():
    """The run holding results-<sha> and build-<sha> is returned with the build name."""
    fake = Fake([run(5)], {5: names()})
    assert find(fake) == (5, f"build-{SHA}")


def test_legacy_bundle_name_accepted():
    """bundle-<sha> counts instead of build-<sha>."""
    fake = Fake([run(5)], {5: names(build="bundle")})
    assert find(fake) == (5, f"bundle-{SHA}")


def test_the_lookup_asks_for_the_exact_artifact_name():
    """The run is found by the artifact name; nothing asks for status=."""
    fake = Fake([run(5)], {5: names()})
    assert find(fake)[0] == 5
    assert fake.paths[0] == f"actions/artifacts?name=results-{SHA}&per_page=100&page=1"
    assert not any("status=" in p for p in fake.paths)


def test_a_newer_bad_run_does_not_hide_an_older_good_one():
    fake = Fake(
        [run(5, 1), run(6, 2, conclusion="failure")], {5: names(), 6: names()}
    )
    assert find(fake)[0] == 5


@pytest.mark.parametrize(
    "path", [PIPELINE + "@refs/heads/x", "/" + PIPELINE, ".github/workflows/other.yml"]
)
def test_only_the_exact_workflow_path_is_trusted(path):
    fake = Fake([run(5, path=path)], {5: names()})
    with pytest.raises(ValueError, match="No successful run"):
        find(fake)


@pytest.mark.parametrize("status", [404, 410])
def test_a_deleted_run_is_skipped_and_the_others_still_count(status):
    fake = Fake([run(5), run(6, 2)], {5: names(), 6: names()}, broken={6: status})
    assert find(fake)[0] == 5


@pytest.mark.parametrize("status", [500, 502, 503, 403, None])
def test_a_failing_run_read_is_not_reported_as_no_run(status):
    """A server fault must not turn into the advice to restart the checks."""
    fake = Fake([run(5), run(6, 2)], {5: names(), 6: names()}, broken={6: status})
    with pytest.raises(GitHubError):
        find(fake)


def test_newest_run_wins():
    """Higher (run_number, run_attempt) wins."""
    fake = Fake(
        [run(1, 3, 1), run(2, 3, 2), run(3, 2, 5)],
        {1: names(), 2: names(), 3: names()},
    )
    assert find(fake)[0] == 2


def test_ambiguous_ordering():
    """Two candidates with equal (run_number, run_attempt) are refused."""
    fake = Fake([run(1, 3, 1), run(2, 3, 1)], {1: names(), 2: names()})
    with pytest.raises(ValueError, match="Ambiguous pipeline run ordering"):
        find(fake)


@pytest.mark.parametrize(
    "over",
    [
        {"path": ".github/workflows/other.yml"},
        {"path": ".github/workflows/pipeline.yml.evil"},
        {"event": "pull_request"},
        {"event": "workflow_dispatch", "head_branch": "feature"},
        {"conclusion": "failure"},
        {"conclusion": None},
    ],
)
def test_untrusted_runs_are_never_chosen(over):
    """Wrong workflow, event, dispatch branch or conclusion is not trusted."""
    fake = Fake([run(5, **over)], {5: names()})
    with pytest.raises(ValueError, match="No successful run with approved artifacts"):
        find(fake)


def test_dispatch_from_main_is_trusted():
    fake = Fake([run(5, event="workflow_dispatch")], {5: names()})
    assert find(fake)[0] == 5


def test_expired_artifacts_are_never_chosen():
    fake = Fake([run(5)], {5: names(expired=True)})
    with pytest.raises(ValueError, match="No successful run with approved artifacts"):
        find(fake)


def test_results_without_build_is_not_chosen():
    fake = Fake([run(5)], {5: [{"name": f"results-{SHA}", "expired": False}]})
    with pytest.raises(ValueError, match="No successful run with approved artifacts"):
        find(fake)


def test_artifacts_of_another_sha_do_not_count():
    fake = Fake([run(5)], {5: names(sha="b" * 40)})
    with pytest.raises(ValueError, match="No successful run with approved artifacts"):
        find(fake)


def test_untrusted_run_loses_to_trusted_one():
    """A better-numbered run of another workflow does not beat the real one."""
    fake = Fake(
        [run(1, 1), run(2, 9, path=".github/workflows/x.yml")],
        {1: names(), 2: names()},
    )
    assert find(fake)[0] == 1


def test_without_the_artifact_there_is_no_run_and_the_run_list_is_not_read():
    """No `results-<sha>`: NOT_FOUND, and not one request goes to the workflow's runs."""
    fake = Fake([run(9)], {9: names()}, by_name=[])
    with pytest.raises(ValueError, match="No successful run with approved artifacts"):
        find(fake)
    assert not any(p.startswith("actions/workflows") for p in fake.paths)


def test_artifacts_of_no_trusted_run_do_not_lead_to_the_run_list():
    fake = Fake([run(5, event="pull_request")], {5: names()})
    with pytest.raises(ValueError, match="No successful run"):
        find(fake)
    assert not any(p.startswith("actions/workflows") for p in fake.paths)


def test_nothing_found():
    fake = Fake([], {}, by_name=[])
    with pytest.raises(ValueError, match="No successful run with approved artifacts"):
        find(fake)


def test_publish_discover_uses_the_shared_lookup():
    """pipeline_artifacts finds the PD-710 run through the same gateway."""
    from tools.publish_discover import pipeline_artifacts

    fake = Fake([run(5)], {5: names()})
    result = pipeline_artifacts(fake, SHA)
    assert result[0] == 5


def test_review_request_uses_the_shared_lookup():
    from tools.review_request import find_pipeline_run

    fake = Fake([run(5)], {5: names()})
    assert find_pipeline_run(fake, SHA)[0] == 5


def test_review_request_missing_run_is_input_error():
    from tools.review_request import ReviewInputError, find_pipeline_run

    with pytest.raises(ReviewInputError, match="Run the checks first") as error:
        find_pipeline_run(Fake([], {}, by_name=[]), SHA, 7)
    assert "pipeline.yml --ref main -f pull_request_number=7" in str(error.value)


@pytest.mark.parametrize("status", [404, 410])
def test_run_artifacts_deleted_between_the_requests_skip_the_run(status):
    """A run found by its artifact can be deleted before its artifact list is read."""

    class Racing(Fake):
        def _request(self, method, path):
            if path.startswith("actions/runs/6/artifacts"):
                raise GitHubError(status)
            return super()._request(method, path)

    fake = Racing([run(5), run(6, 2)], {5: names(), 6: names()})
    assert find(fake)[0] == 5


def test_run_artifacts_failing_for_another_reason_abort_the_lookup():
    class Failing(Fake):
        def _request(self, method, path):
            if path.startswith("actions/runs/6/artifacts"):
                raise GitHubError(502)
            return super()._request(method, path)

    with pytest.raises(GitHubError):
        find(Failing([run(5), run(6, 2)], {5: names(), 6: names()}))
