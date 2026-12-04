"""Run the real-bar check on a pull request: find the build, prepare the request, report."""

import argparse
import json
import os
import re
import sys
import traceback
from pathlib import Path

from tools.bar_report import (
    bar_media,
    bar_verdict,
    post_comment,
    post_refusal,
    render_refusal,
    render_report,
)
from tools.bar_request import build_request, run_numbers
from tools.check_registry import blocks
from tools.lib_github import GitHubError, GitHubGateway, paged
from tools.lib_pipeline_runs import NOT_FOUND, find_pipeline_run
from tools.pipeline_report import read_extra, read_results
from tools.validate_scope import PATH_PATTERN, SHA_PATTERN


class BarInputError(ValueError):
    """Why the check cannot start; the text is shown in the log and in the pull request."""


def gateway_from_env() -> GitHubGateway:
    """The repository gateway of the job; the token stays in the environment."""
    return GitHubGateway(
        os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    )


def discover(gateway: GitHubGateway, number: int) -> dict[str, object]:
    """
    Resolve an open application PR to its head commit and the pipeline run that checked it.

    Nothing of the PR is run or downloaded here. A PR that removes an app, changes anything but
    one manifest or is not open has nothing to put on a bar.
    """
    pull = gateway._request("GET", f"pulls/{number}")
    head = pull.get("head") if isinstance(pull, dict) else None
    sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(pull, dict) or pull.get("state") != "open":
        raise BarInputError("The pull request is not open")
    if not isinstance(sha, str) or not SHA_PATTERN.fullmatch(sha):
        raise BarInputError("Invalid pull request head")
    files = paged(gateway, f"pulls/{number}/files")
    path = files[0].get("filename") if len(files) == 1 else None
    if not isinstance(path, str) or not PATH_PATTERN.fullmatch(path):
        raise BarInputError(
            "The pull request must change exactly one application manifest"
        )
    if files[0].get("status") not in {"added", "modified"}:
        raise BarInputError(
            "The pull request removes an application: there is nothing to run on a bar"
        )
    try:
        run_id, build_artifact = find_pipeline_run(gateway, sha)
    except ValueError as error:
        if str(error) != NOT_FOUND:
            raise BarInputError(
                "Could not tell which pipeline run checked this commit"
            ) from None
        raise BarInputError(
            "There is no finished pipeline run for this commit. Start the PR checks with "
            f"`gh workflow run pipeline.yml --ref main -f pull_request_number={number}`, "
            "then run this check again"
        ) from None
    return {
        "pr_number": number,
        "head_sha": sha,
        "run_id": run_id,
        "build_artifact": build_artifact,
        "app_id": path.split("/")[1],
    }


def prepare_request(
    build_dir: Path, results: Path, app_id: str, head_sha: str, output: Path
) -> dict[str, str]:
    """
    The `bar-request.json` of this run, from the checked build, if the PR checks passed.

    The verdict is the one the pipeline published for exactly this commit.
    """
    try:
        findings, extra = read_results(results), read_extra(results)
    except (OSError, ValueError, TypeError):
        raise BarInputError(
            "The results of the PR checks are unreadable; run the checks again"
        ) from None
    if extra["skip_reason"] == "removal":
        raise BarInputError(
            "The pull request removes an application: there is nothing to run on a bar"
        )
    if any(blocks(item["id"], item["result"]) for item in findings):
        raise BarInputError(
            "The PR checks do not pass for this commit; the author fixes them first"
        )
    run_id, attempt = run_numbers()
    request, meta = build_request(build_dir, app_id, head_sha, run_id, attempt)
    output.mkdir(parents=True, exist_ok=True)
    (output / "bar-request.json").write_text(
        json.dumps(request, indent=2) + "\n", encoding="utf-8"
    )
    return {
        "version": request["version"],
        "api_version": str(meta.get("api_version", "")),
    }


def export(items: dict[str, object]) -> None:
    """Append workflow outputs."""
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
        file.writelines(f"{key}={value}\n" for key, value in items.items())


def command_discover(args: argparse.Namespace) -> int:
    """Export the PR facts; the PR number first, so a refusal can still be shown there."""
    gateway = gateway_from_env()
    export({"pr_number": args.pr})
    result = discover(gateway, args.pr)
    export(result)
    print(json.dumps(result))
    return 0


def command_request(args: argparse.Namespace) -> int:
    """Write the request and export what the report needs."""
    result = prepare_request(
        args.build_dir, args.results, args.app_id, args.head, args.output
    )
    export(result)
    print(json.dumps(result))
    return 0


def command_report(args: argparse.Namespace) -> int:
    """Post or update the bar comment: the verdict of this run, or why it did not start."""
    gateway = gateway_from_env()
    run_url = os.environ.get("RUN_URL", "")
    if args.refused is not None:
        reason = args.refused or "The check could not be prepared; see the run log."
        if not post_refusal(gateway, args.pr, render_refusal(reason, run_url)):
            print(f"Not started ({reason}); the earlier result in the PR is kept")
        return 0
    run, attempt = run_numbers()
    verdict = bar_verdict(
        args.request, args.result, args.head, run, attempt, args.job_result
    )
    media = bar_media(
        verdict.observed, run, os.environ.get("BAR_ARTIFACT_URL", ""), run_url
    )
    try:
        newer = gateway.pull_head(args.pr) != args.head
    except (GitHubError, ValueError):
        newer = False
    body = render_report(
        verdict,
        head=args.head,
        api_version=args.api_version,
        run_url=run_url,
        media=media,
        newer=newer,
        requested_by=args.requested_by,
    )
    post_comment(gateway, args.pr, body)
    print(f"Bar check: {verdict.kind}")
    return 0


def main() -> int:
    """Entry point of the workflow steps; a refusal prints one clear line and exports `failure`."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    find = commands.add_parser("discover")
    find.add_argument("--pr", type=int, required=True)
    make = commands.add_parser("request")
    make.add_argument("--build-dir", type=Path, required=True)
    make.add_argument("--results", type=Path, required=True)
    make.add_argument("--app-id", required=True)
    make.add_argument("--head", required=True)
    make.add_argument("--output", type=Path, required=True)
    report = commands.add_parser("report")
    report.add_argument("--pr", type=int, required=True)
    report.add_argument("--head", default="")
    report.add_argument("--request", type=Path)
    report.add_argument("--result", type=Path)
    report.add_argument("--job-result", default="")
    report.add_argument("--api-version", default="")
    report.add_argument("--requested-by", default="")
    report.add_argument("--refused", default=None)
    args = parser.parse_args()
    try:
        if args.command == "report":
            if args.refused is None and not (
                args.request and args.result and SHA_PATTERN.fullmatch(args.head)
            ):
                parser.error(
                    "--request, --result and a full --head are required without --refused"
                )
            return command_report(args)
        return (
            command_discover(args)
            if args.command == "discover"
            else command_request(args)
        )
    except BarInputError as error:
        print(f"Bar check not started: {error}")
        export({"failure": re.sub(r"[\r\n]+", " ", str(error))})
        return 1
    except Exception:  # noqa: BLE001
        traceback.print_exc(file=sys.stderr)
        print("Bar check failed: see the log above")
        export({"failure": "the check could not be prepared; see the run log"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
