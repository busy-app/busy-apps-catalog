"""The comment of a real-bar check: the verdict, the evidence and the commit that was checked."""

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from tools.bar import BINDING, judge, read_json
from tools.lib_github import GitHubGateway
from tools.lib_media import render_media

MARKER = "<!-- busy-catalog-bar -->"
BOT = "github-actions[bot]"
STAND_NOT_RUN = "The check on the real bar was not run because of the test stand; the moderator decides."
FIRMWARE = "[0-9]+\\.[0-9]+\\.[0-9]+"
ARTIFACT_URL = re.compile(
    r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/([1-9][0-9]*)/artifacts/[1-9][0-9]*"
)
HEADLINES = {
    "pass": "✅ **Passed on the real bar.** The app ran for a minute without errors.",
    "fail": "❌ **The application failed on the real bar.**",
    "stand": "⚠️ **Not run: the test stand.** This says nothing bad about the application.",
}
STAND_KINDS = {
    "serial_log_silent": "no native application logs were received",
    "native_log_unavailable": "the BAR log stream over USB CLI could not be opened",
    "native_log_closed": "the BAR log connection closed during observation",
    "native_log_flood": "the BAR log exceeded the observation limit",
    "native_line_too_long": "a BAR log line exceeded the observation limit",
}


class Verdict(NamedTuple):
    """`pass`, `fail` (the application) or `stand` (the stand did not give an answer)."""

    kind: str
    detail: str
    observed: dict | None


def bar_verdict(
    request: Path, evidence: Path, head: str, run: int, attempt: int, job: str
) -> Verdict:
    """
    The verdict for the hardware result of this run, and the evidence to keep (only on a pass).

    Only an application fault in a result of this run is a `fail`; the stand never fails the author.
    """

    def stand(why: str) -> Verdict:
        return Verdict("stand", f"{STAND_NOT_RUN} ({why}.)", None)

    if job in {"cancelled", "skipped"}:
        return stand("the BAR stand was not available or did not finish in time")
    try:
        expected = read_json(request)
        if (
            expected.get("head_sha"),
            expected.get("run_id"),
            expected.get("run_attempt"),
        ) != (head, run, attempt):
            return stand("the hardware request belongs to another run")
        observed = read_json(evidence)
    except (OSError, ValueError):
        return stand("there is no usable result from the hardware job")
    verdict, why = judge(observed, expected)
    if verdict == "pass":
        return Verdict("pass", "", observed)
    if verdict == "fail":
        return Verdict("fail", f"Failed on the real bar: {why}.", None)
    if all(observed.get(key) == expected.get(key) for key in BINDING):
        error = observed.get("error")
        kind = error.get("kind") if isinstance(error, dict) else None
        if isinstance(kind, str):
            why = STAND_KINDS.get(kind, why)
    return stand(why)


def bar_media(
    result: object, run: int, artifact_url: str, run_url: str
) -> dict[str, object] | None:
    """Link only this run's captures; the result must be of this run and its images hashed."""
    match = ARTIFACT_URL.fullmatch(artifact_url)
    if (
        not match
        or not artifact_url.startswith(run_url + "/artifacts/")
        or int(match[1]) != run
    ):
        return None
    if not isinstance(result, dict) or result.get("run_id") != run:
        return None
    firmware, seconds, artifacts = (
        result.get("firmware"),
        result.get("observed_seconds"),
        result.get("artifacts"),
    )
    version = firmware.get("version") if isinstance(firmware, dict) else None
    if not isinstance(version, str) or not re.fullmatch(FIRMWARE, version):
        return None
    if (
        type(seconds) is not int
        or not 0 <= seconds <= 60
        or not isinstance(artifacts, dict)
    ):
        return None
    screenshots = [
        name
        for name in ("front.png", "back.png")
        if re.fullmatch(r"[0-9a-f]{64}", str(artifacts.get(name, "")))
    ]
    if not screenshots:
        return None
    return {
        "artifact_url": artifact_url,
        "firmware_version": version,
        "observed_seconds": seconds,
        "screenshots": screenshots,
    }


def render_report(
    verdict: Verdict,
    *,
    head: str,
    api_version: str,
    run_url: str,
    media: Mapping[str, object] | None,
    newer: bool,
    requested_by: str = "",
) -> str:
    """The comment body. Every value comes from the trusted discover or the checked result."""
    lines = [MARKER, "## Check on a real BAR", "", HEADLINES[verdict.kind], ""]
    if verdict.detail:
        lines.extend([verdict.detail, ""])
    lines.append(f"- Checked commit: `{head}`")
    if newer:
        lines.append(
            "- ⚠️ The pull request has a newer commit; this result is about the commit above."
        )
    if media:
        lines.append(f"- Firmware: {media['firmware_version']}")
    if re.fullmatch(FIRMWARE, api_version):
        lines.append(f"- App API line: {api_version}")
    if requested_by and re.fullmatch(
        r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", requested_by
    ):
        lines.append(f"- Started by: {requested_by}")
    lines.append(f"- [Workflow run]({run_url})")
    lines.extend(render_media(None, media))
    return "\n".join(lines) + "\n"


def render_refusal(reason: str, run_url: str) -> str:
    """The comment for a check that was not started: why, and where to read more."""
    return (
        "\n".join(
            [
                MARKER,
                "## Check on a real BAR",
                "",
                "➖ **Not started.**",
                "",
                reason,
                "",
                f"[Workflow run]({run_url})",
            ]
        )
        + "\n"
    )


def find_comment(
    comments: Sequence[Mapping[str, object]], bot_login: str
) -> int | None:
    """The bot's own bar comment; a marker in another user's comment is ignored."""
    for comment in comments:
        user = comment.get("user")
        if (
            isinstance(user, dict)
            and user.get("login") == bot_login
            and isinstance(comment.get("body"), str)
            and MARKER in comment["body"]
            and type(comment.get("id")) is int
        ):
            return comment["id"]
    return None


def post_refusal(
    gateway: GitHubGateway, number: int, body: str, bot_login: str = BOT
) -> bool:
    """
    Show a check that was not started, but never over an earlier result: that stays.

    Returns whether the comment was created; the reason is in the run log either way.
    """
    if find_comment(gateway.comments(number), bot_login) is not None:
        return False
    gateway.create_comment(number, body)
    return True


def post_comment(
    gateway: GitHubGateway, number: int, body: str, bot_login: str = BOT
) -> None:
    """Create the bar comment, or update the bot's previous one: never a second."""
    comment_id = find_comment(gateway.comments(number), bot_login)
    if comment_id is None:
        gateway.create_comment(number, body)
    else:
        gateway.update_comment(comment_id, body)
