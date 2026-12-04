"""Button descriptions (`controls`) of a manifest: the How to use block of the app page."""

from collections.abc import Mapping

from tools.check_registry import outcome

KEYS = ("start", "encoder", "ok", "back")
MIN_LENGTH = 2
MAX_LENGTH = 120


def controls_of(manifest: object) -> Mapping[str, object] | None:
    """The `controls` mapping of a parsed manifest; None when absent or not a mapping."""
    value = manifest.get("controls") if isinstance(manifest, Mapping) else None
    return value if isinstance(value, Mapping) else None


def controls_findings(manifest: object) -> list[dict[str, str]]:
    """
    Length, line-break and `@file` problems of the button texts.

    Wrong keys and non-string values are the schema's business, so they are skipped here.
    """
    controls = controls_of(manifest)
    if controls is None:
        return []
    findings = []
    for key in KEYS:
        value = controls.get(key)
        if not isinstance(value, str):
            continue
        text = value.strip()
        if text.startswith("@"):
            detail = f"controls.{key} must be inline text, not a file reference"
        elif "\r" in value or "\x00" in value:
            detail = (
                f"controls.{key} must not contain carriage returns or NUL characters"
            )
        elif text and not MIN_LENGTH <= len(text) <= MAX_LENGTH:
            detail = (
                f"controls.{key} is {len(text)} characters, "
                f"expected {MIN_LENGTH}–{MAX_LENGTH}"
            )
        else:
            continue
        findings.append(outcome("controls_text", "fail", detail))
    return findings


def normalize_controls(manifest: object) -> dict[str, str] | None:
    """
    The texts the backend gets: stripped, in a fixed key order, only the given keys.

    None when the manifest has no `controls`, so nothing is sent.
    """
    controls = controls_of(manifest)
    if controls is None:
        return None
    return {
        key: controls[key].strip() for key in KEYS if isinstance(controls.get(key), str)
    }
