"""Tests for identifying eligible approved publication inputs."""

import pytest

from tools.lib_merge import select_approver, select_merged_pr


def test_merge_and_current_approval() -> None:
    """
    Require the exact merge and a current approval by another human.

    Later change requests invalidate an earlier approval from that reviewer.
    """
    sha, head = "a" * 40, "b" * 40
    assert (
        select_merged_pr(
            [{"merge_commit_sha": sha, "merged_at": "now", "state": "closed"}], sha
        )["state"]
        == "closed"
    )
    approve = {
        "user": {"login": "reviewer", "type": "User"},
        "state": "APPROVED",
        "commit_id": head,
        "submitted_at": "2026-01-01T00:00:00Z",
    }
    assert select_approver([approve], head, "author") == "reviewer"
    reject = {
        "user": {"login": "second-reviewer", "type": "User"},
        "state": "CHANGES_REQUESTED",
        "commit_id": head,
        "submitted_at": "2026-01-02T00:00:00Z",
    }
    with pytest.raises(ValueError, match="requested changes"):
        select_approver([approve, reject], head, "author")
    later = {
        **approve,
        "state": "CHANGES_REQUESTED",
        "submitted_at": "2026-01-02T00:00:00Z",
    }
    with pytest.raises(ValueError):
        select_approver([approve, later], head, "author")
    with pytest.raises(ValueError):
        select_approver([approve], "c" * 40, "author")


def test_old_bundle_artifact_name_is_still_found() -> None:
    """Runs built before the rename (`bundle-<sha>`) can still be published."""
    from tools.lib_merge import build_artifact_name

    head = "a" * 40
    assert (
        build_artifact_name({f"build-{head}", f"bundle-{head}"}, head)
        == f"build-{head}"
    )
    assert build_artifact_name({f"bundle-{head}"}, head) == f"bundle-{head}"
    assert build_artifact_name({f"results-{head}"}, head) is None
