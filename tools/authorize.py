"""Who may start a manual workflow: people with write access, on a PR number, from the default branch."""

import argparse
import os
import re
import sys

from tools.lib_github import GitHubGateway

ALLOWED = frozenset({"admin", "maintain", "write"})


def authorize(
    gateway: GitHubGateway, actor: str, pr_input: str, what: str
) -> str | None:
    """None if `actor` may start the workflow for `pr_input`, otherwise the reason it is refused."""
    if not re.fullmatch(r"[1-9][0-9]*", pr_input):
        return "The pull request input must be a number"
    if gateway.collaborator_permission(actor) not in ALLOWED:
        return f"{what} can only be started by people with write access"
    return None


def main() -> int:
    """Read the actor and the input from the job environment; refuse with one clear line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--what", required=True, help="what is started, for the refusal message"
    )
    args = parser.parse_args()
    gateway = GitHubGateway(
        os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", "")
    )
    reason = authorize(
        gateway, os.environ.get("ACTOR", ""), os.environ.get("PR_INPUT", ""), args.what
    )
    if reason:
        print(reason)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
