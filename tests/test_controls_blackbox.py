"""Black-box tests for the optional manifest `controls` field."""

from pathlib import Path

import pytest
import yaml

from tools.check_manifest import validate
from tools.check_registry import blocks, outcome
from tools.lib_comment import render_comment
from tools.pipeline_check import stage_results

APP_ID = "app.busy.clock"
KEYS = ("start", "encoder", "ok", "back")


def base() -> dict:
    """Return a minimal valid manifest without `controls`."""
    return {
        "sourcecode": {
            "type": "git",
            "location": {
                "origin": "https://github.com/busy-app/clock.git",
                "commit_sha": "a" * 40,
                "subdir": ".",
            },
        },
        "category": "clocks",
        "short_description": "A small clock for the bar",
        "description": "A clock application that shows the time on the bar. " * 2,
        "changelog": "Initial release of the clock",
        "screenshots": ["screenshots/1.png"],
    }


def write(tmp_path: Path, controls=..., raw: str | None = None) -> Path:
    """Write a manifest with the given `controls` value (Ellipsis = absent)."""
    data = base()
    if controls is not ...:
        data["controls"] = controls
    path = tmp_path / APP_ID / "manifest.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(raw if raw is not None else yaml.safe_dump(data))
    return path


def ids(findings) -> set[str]:
    """Collect check ids of blocking findings."""
    return {f["id"] for f in findings if blocks(f["id"], f["result"])}


def test_baseline_manifest_is_valid(tmp_path: Path) -> None:
    """Guard: the fixture itself is valid, so failures below come from controls."""
    assert validate(write(tmp_path)) == []


@pytest.mark.parametrize(
    "controls",
    [
        {"start": "Start timer", "encoder": "Scroll", "ok": "Confirm", "back": "Back"},
        {"ok": "Confirm"},
        {},
        {"start": "", "encoder": "", "ok": "", "back": ""},
        {"start": "", "ok": "Confirm"},
        {"start": "ab"},
        {"start": "x" * 120},
        {"start": "  ab  "},
        {"start": "line one\nline two"},
        {"start": "has @ inside"},
        {"start": " " * 3 + "ab"},
    ],
)
def test_valid_controls(tmp_path: Path, controls) -> None:
    """Any subset of keys with allowed values validates cleanly."""
    assert validate(write(tmp_path, controls)) == []


def test_absent_controls_is_valid(tmp_path: Path) -> None:
    """The field is optional."""
    assert validate(write(tmp_path)) == []


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(
    "value",
    [
        "x",
        "x" * 121,
        " x ",
        "@README.md",
        "@",
        "a\rb",
        "ok\r\nok",
    ],
)
def test_bad_text_is_controls_text(tmp_path: Path, key: str, value: str) -> None:
    """Length, leading @ and carriage returns block under `controls_text`."""
    findings = validate(write(tmp_path, {key: value}))
    assert "controls_text" in ids(findings)
    assert "manifest_schema" not in ids(findings)


def test_text_error_names_the_key(tmp_path: Path) -> None:
    """The detail points the author at the offending key."""
    findings = validate(write(tmp_path, {"encoder": "x"}))
    details = [f.get("detail", "") for f in findings if f["id"] == "controls_text"]
    assert details and all("encoder" in d for d in details)


def test_length_counts_after_strip(tmp_path: Path) -> None:
    """Padding does not make a 1-char value valid; 120 chars plus padding is ok."""
    assert "controls_text" in ids(validate(write(tmp_path, {"ok": "  x  "})))
    assert validate(write(tmp_path, {"ok": " " + "x" * 120 + " "})) == []


def test_at_after_strip_still_error(tmp_path: Path) -> None:
    """Leading whitespace does not hide an @ reference."""
    assert "controls_text" in ids(validate(write(tmp_path, {"ok": "  @file.md"})))


@pytest.mark.parametrize(
    "controls",
    [
        {"menu": "Open menu"},
        {"start": "Start", "extra": "Nope"},
        {"start": 5},
        {"start": None},
        {"start": ["a", "b"]},
        {"start": {"a": "b"}},
        {"start": True},
        "just a string",
        ["start"],
        None,
        5,
    ],
)
def test_schema_errors(tmp_path: Path, controls) -> None:
    """Unknown keys, non-string values and a non-mapping are schema errors."""
    findings = validate(write(tmp_path, controls))
    assert "manifest_schema" in ids(findings)


def test_yaml_null_value_is_schema_error(tmp_path: Path) -> None:
    """A bare `start:` (null) is not an empty description."""
    data = yaml.safe_dump(base()) + "controls:\n  start:\n"
    assert "manifest_schema" in ids(validate(write(tmp_path, raw=data)))


def test_multiple_bad_keys_all_reported(tmp_path: Path) -> None:
    """Each broken key yields its own finding."""
    findings = validate(write(tmp_path, {"start": "x", "back": "y"}))
    texts = [f for f in findings if f["id"] == "controls_text"]
    assert len(texts) >= 2


def results(tmp_path: Path, controls=...) -> dict:
    """Run stage_results on a manifest with no build output."""
    manifest = write(tmp_path, controls)
    return stage_results(None, APP_ID, author_attested=True, manifest=manifest)


def check_ids(result: dict) -> list[str]:
    """List check ids of a results dict."""
    return [c["id"] for c in result["checks"]]


def test_missing_controls_gives_nonblocking_note(tmp_path: Path) -> None:
    """No field: a `controls_missing` note that never blocks."""
    result = results(tmp_path)
    notes = [c for c in result["checks"] if c["id"] == "controls_missing"]
    assert len(notes) == 1
    assert not blocks(notes[0]["id"], notes[0]["result"])


@pytest.mark.parametrize(
    "controls", [{"ok": "Confirm"}, {}, {"start": ""}, {"start": "Start timer"}]
)
def test_present_controls_gives_no_note(tmp_path: Path, controls) -> None:
    """Any present field, even empty, silences the note."""
    assert "controls_missing" not in check_ids(results(tmp_path, controls))


def test_invalid_controls_is_blocking_and_no_note(tmp_path: Path) -> None:
    """A bad field blocks through stage_results and gets no missing note."""
    result = results(tmp_path, {"start": "x"})
    assert "controls_missing" not in check_ids(result)
    assert any(
        c["id"] == "controls_text" and blocks(c["id"], c["result"])
        for c in result["checks"]
    )
    assert result["status"] == "fail"


def test_note_alone_does_not_block_status(tmp_path: Path) -> None:
    """The note is never the reason for a failing status."""
    result = results(tmp_path)
    blocking = [c for c in result["checks"] if blocks(c["id"], c["result"])]
    assert "controls_missing" not in {c["id"] for c in blocking}


def test_note_renders_in_own_section_and_stays_passed() -> None:
    """The headline remains Passed; the note is neither warning nor error."""
    text = render_comment([outcome("controls_missing")])
    first = text.splitlines()[3]
    assert "✅ Passed" in first
    assert "warning" not in text.lower()
    assert "Action required" not in text
    assert "controls" in text
    assert "Note" in text
    assert "⚠️" not in text and "❌" not in text


def test_no_note_section_without_finding() -> None:
    """A clean comment has no note section."""
    text = render_comment([])
    assert "Note" not in text and "`controls`" not in text


def test_note_does_not_hide_real_warning() -> None:
    """With a real warning the headline is the warning one, note stays separate."""
    text = render_comment([outcome("controls_missing"), outcome("category_alias")])
    assert "⚠️ Passed with warnings" in text


def test_blocking_controls_text_renders_as_action_required() -> None:
    """A controls_text failure is a red verdict."""
    text = render_comment([outcome("controls_text", "fail", "controls.start is bad")])
    assert "❌ Action required" in text
    assert "controls.start is bad" in text


def test_missing_note_with_failure_keeps_failure_headline() -> None:
    """The note does not soften a real failure."""
    text = render_comment([outcome("controls_missing"), outcome("source_commit")])
    assert "❌ Action required" in text
