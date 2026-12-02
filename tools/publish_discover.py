"""Discover trusted inputs for a merged catalog submission."""

import argparse
import base64
import json
import os
import re
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

from tools.check_catalog import source_repository
from tools.lib_authorship import REDIRECTED
from tools.lib_github import GitHubError, GitHubGateway, paged
from tools.lib_merge import (
    CHANGES_REQUESTED,
    ApprovalError,
    select_approver,
    select_merged_pr,
)
from tools.lib_pipeline_runs import NOT_FOUND, find_pipeline_run
from tools.validate_scope import PATH_PATTERN, SHA_PATTERN, removed_folder

PAUSES = (2, 4, 8, 16)


def find_merged_pr(gateway: GitHubGateway, merge_sha: str) -> dict:
    """
    Find the one merged PR of a commit, waiting while GitHub has not linked them yet.

    Right after a squash merge the commit can briefly have no PR: that case is retried
    after 2, 4, 8 and 16 s. More than one candidate fails at once.
    """
    for pause in (*PAUSES, None):
        pulls = paged(gateway, f"commits/{merge_sha}/pulls")
        matches = [
            item
            for item in pulls
            if item.get("merge_commit_sha") == merge_sha
            and item.get("merged_at")
            and item.get("state") == "closed"
        ]
        if matches or pause is None:
            return dict(select_merged_pr(pulls, merge_sha))
        time.sleep(pause)
    raise AssertionError("unreachable")


def merged_pr_facts(pull: dict) -> tuple[int, str, str]:
    """Number, head commit and author login of the merged PR; anything odd is an error."""
    number = pull.get("number")
    head = pull.get("head")
    user = pull.get("user")
    sha = head.get("sha") if isinstance(head, dict) else None
    author = user.get("login") if isinstance(user, dict) else None
    if (
        type(number) is not int
        or number < 1
        or not isinstance(sha, str)
        or not SHA_PATTERN.fullmatch(sha)
        or not isinstance(author, str)
    ):
        raise ValueError("Invalid merged pull request")
    return number, sha, author


def folder_in_commit(gateway: GitHubGateway, folder: str, sha: str) -> bool:
    """True if `applications/<folder>` exists in the commit."""
    try:
        gateway._request(
            "GET", f"contents/applications/{quote(folder, safe='')}?ref={sha}"
        )
    except RuntimeError as error:
        if "HTTP 404" in str(error):
            return False
        raise
    return True


def fetch_manifest(gateway: GitHubGateway, path: str, sha: str) -> bytes:
    """The manifest as it was at the PR head, downloaded as data and size-checked."""
    content = gateway._request("GET", f"contents/{quote(path, safe='/')}?ref={sha}")
    if (
        not isinstance(content, dict)
        or content.get("encoding") != "base64"
        or not isinstance(content.get("content"), str)
        or len(content["content"]) > 131072
    ):
        raise ValueError("Invalid manifest response")
    manifest = base64.b64decode("".join(content["content"].split()), validate=True)
    if len(manifest) > 65536:
        raise ValueError("Manifest exceeds size limit")
    return manifest


def pipeline_artifacts(gateway: GitHubGateway, sha: str) -> tuple[int, str | None]:
    """The newest trusted pipeline run with both artifacts of `sha`, and the build name."""
    return find_pipeline_run(gateway, sha)


def discover(
    gateway: GitHubGateway,
    merge_sha: str,
    output: Path,
    announce: Callable[[dict[str, object]], None] | None = None,
) -> dict[str, object]:
    """
    Resolve the merged PR, current approval and exact pipeline artifact run.

    The original manifest is downloaded as data, never executed. `announce` gets the PR number
    and the merge commit as soon as the PR is found, before any step that can fail, so a
    failure can still be reported in that PR.
    """
    if not SHA_PATTERN.fullmatch(merge_sha):
        raise ValueError("Invalid merge SHA")
    number, sha, author = merged_pr_facts(find_merged_pr(gateway, merge_sha))
    if announce is not None:
        announce({"pr_number": number, "merge_sha": merge_sha})
    files = paged(gateway, f"pulls/{number}/files")
    if not any(
        isinstance(item.get("filename"), str)
        and PATH_PATTERN.fullmatch(item["filename"])
        for item in files
    ):
        print(
            "Maintenance merge: no application manifests changed; publication skipped."
        )
        return {"skip": "true"}
    reviews = paged(gateway, f"pulls/{number}/reviews")
    approver = select_approver(reviews, sha, author)
    if re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", approver) is None:
        raise ValueError("Invalid reviewer login")
    folder = removed_folder(
        [
            ("D" if item.get("status") == "removed" else "M", str(item.get("filename")))
            for item in files
        ],
        lambda name: folder_in_commit(gateway, name, merge_sha),
    )
    if folder is not None:
        return {
            "skip": "false",
            "kind": "remove",
            "pr_number": number,
            "head_sha": sha,
            "merge_sha": merge_sha,
            "app_id": folder,
            "approved_by": approver,
        }
    if len(files) != 1 or files[0].get("status") not in {"added", "modified"}:
        raise NotReportable("Merged PR must contain one application manifest")
    path = files[0].get("filename")
    if not isinstance(path, str) or not PATH_PATTERN.fullmatch(path):
        raise ValueError("Invalid application manifest path")
    manifest = fetch_manifest(gateway, path, sha)
    repository = source_repository(manifest)
    try:
        author = GitHubGateway(repository, gateway._token).owner_login()
    except GitHubError as error:
        # Only the source repository's answer is "not found" in the author's sense: a 404
        # from our own repository's API (a deleted run, say) is not.
        if error.status in {404, 410, 451}:
            raise SourceMissing from None
        raise
    # A transferred repository follows the redirect to its new owner, who would become the
    # author and take over the removal rights: a maintainer decides that, not the pipeline.
    if author.lower() != repository.split("/")[0].lower():
        raise SourceTransferred
    run_id, build_artifact = pipeline_artifacts(gateway, sha)
    output.mkdir(parents=True, exist_ok=False)
    (output / "manifest.yml").write_bytes(manifest)
    return {
        "skip": "false",
        "kind": "publish",
        "pr_number": number,
        "head_sha": sha,
        "merge_sha": merge_sha,
        "app_id": path.split("/")[1],
        "approved_by": approver,
        "run_id": run_id,
        "author": author,
        "build_artifact": build_artifact,
    }


class SourceMissing(Exception):
    """The repository named in the manifest does not exist (any more) or is private."""


class SourceTransferred(Exception):
    """The repository named in the manifest now belongs to another owner."""


class NotReportable(ValueError):
    """A merge this publication does not handle (not one app): the run is red, no PR comment."""


def failure_reason(error: Exception) -> str:
    """A short reason for the PR comment: no trace, no URL, no secret, no exception text."""
    if isinstance(error, ValueError) and str(error) == NOT_FOUND:
        return (
            "no pipeline run with the approved artifacts was found: the checks expired or "
            "did not pass the trust rules, and the checks of a merged pull request cannot "
            "be restarted. Open a new pull request with a newer version"
        )
    if isinstance(error, ApprovalError):
        return (
            "a reviewer requested changes that are still open"
            if str(error) == CHANGES_REQUESTED
            else "the pull request has no current approval from another reviewer"
        )
    if isinstance(error, SourceTransferred):
        return (
            "the source repository was transferred to another owner; "
            "a maintainer has to decide"
        )
    if isinstance(error, SourceMissing):
        return "the source repository was not found: it was deleted or made private"
    if isinstance(error, GitHubError) and error.status in REDIRECTED:
        return (
            "GitHub redirected the lookup of the source repository somewhere that is not "
            "followed; a maintainer has to look"
        )
    return (
        "the publication inputs could not be found; see the run log. If the cause was "
        "temporary, a maintainer can publish again (Maintainers.md, Publication did not run)"
    )


def main() -> int:
    """
    Discover publication inputs and export safe workflow outputs.

    No application code or build data is executed in this job. The PR number is exported as
    soon as it is known and a failure leaves a short reason, so the report job can say so.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--merge", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = Path(os.environ["GITHUB_OUTPUT"])

    def export(items: dict[str, object]) -> None:
        with output.open("a", encoding="utf-8") as file:
            file.writelines(f"{key}={value}\n" for key, value in items.items())

    gateway = GitHubGateway(
        os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    )
    try:
        result = discover(gateway, args.merge, args.output, announce=export)
    except Exception as error:  # noqa: BLE001 - every failure is reported, none is swallowed
        traceback.print_exc()
        export({"failure": failure_reason(error)})
        if isinstance(error, NotReportable):
            export({"quiet": "true"})
        return 1
    export(result)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
