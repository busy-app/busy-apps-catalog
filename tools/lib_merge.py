"""Select the merged pull request and its current approval; name the build artifact."""

from collections.abc import Collection, Mapping, Sequence

NO_APPROVAL = "No current approval from another human reviewer"
CHANGES_REQUESTED = "A reviewer requested changes; resolve and obtain a new approval"


class ApprovalError(ValueError):
    """The merged PR has no usable approval; `str(error)` is `NO_APPROVAL` or `CHANGES_REQUESTED`."""


def select_merged_pr(
    pulls: Sequence[Mapping[str, object]], merge_sha: str
) -> Mapping[str, object]:
    """
    Identify exactly one merged PR whose merge commit matches the push.

    Direct pushes or ambiguous results are never eligible for publication.
    """
    matches = [
        item
        for item in pulls
        if item.get("merge_commit_sha") == merge_sha
        and item.get("merged_at")
        and item.get("state") == "closed"
    ]
    if len(matches) != 1:
        raise ValueError("Expected exactly one merged pull request")
    return matches[0]


def select_approver(
    reviews: Sequence[Mapping[str, object]], head_sha: str, author: str
) -> str:
    """
    Select a human reviewer whose latest review approves the exact head commit.

    A reviewer's later dismissal or change request supersedes their earlier approval.
    """
    latest = {}
    for review in reviews:
        user = review.get("user")
        login = user.get("login") if isinstance(user, dict) else None
        kind = user.get("type") if isinstance(user, dict) else None
        timestamp = review.get("submitted_at")
        state = review.get("state")
        if (
            not isinstance(login, str)
            or kind != "User"
            or login.lower() == author.lower()
            or not isinstance(timestamp, str)
            or not isinstance(state, str)
        ):
            continue
        if state not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        previous = latest.get(login.lower())
        if previous is None or timestamp > previous["submitted_at"]:
            latest[login.lower()] = review
    if any(review.get("state") == "CHANGES_REQUESTED" for review in latest.values()):
        raise ApprovalError(CHANGES_REQUESTED)
    for review in latest.values():
        if review.get("state") == "APPROVED" and review.get("commit_id") == head_sha:
            return review["user"]["login"]
    raise ApprovalError(NO_APPROVAL)


def build_artifact_name(names: Collection[object], head_sha: str) -> str | None:
    """
    Name of the build artifact of a run: `build-<sha>`, or the old `bundle-<sha>`.

    TODO(2026-11-20): runs built before the rename are gone by then; drop the old name.
    """
    for name in (f"build-{head_sha}", f"bundle-{head_sha}"):
        if name in names:
            return name
    return None
