"""The request for the real-bar check: which package of which run the bar must install."""

import os
from pathlib import Path

from tools.bar import digest, validate_request
from tools.pipeline_check import package_inventory


def build_request(
    build_dir: Path, app_id: str, head_sha: str, run_id: int, run_attempt: int
) -> tuple[dict, dict]:
    """
    The `bar-request.json` content and the app manifest it was read from.

    The request names the package by its digest and the run that asked for the check, so a
    result of another package or another run is never taken for this one.
    """
    package = build_dir / "package.tgz"
    _, meta = package_inventory(package, app_id)
    request = {
        "app_id": app_id,
        "version": meta["version"],
        "package_sha256": digest(package),
        "head_sha": head_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
    }
    validate_request(request)
    return request, meta


def run_numbers() -> tuple[int, int]:
    """The run id and attempt of the current workflow run."""
    return int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
