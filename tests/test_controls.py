"""Button descriptions (`controls`): schema, checks, note, reviewer section and notice data."""

import json
import re
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from tools.check_manifest import validate
from tools.check_registry import REGISTRY, blocks, outcome
from tools.lib_comment import render_comment, verdict
from tools.lib_controls import KEYS, normalize_controls
from tools.lib_publication_data import notice_data, with_approved_controls
from tools.pipeline_check import manifest_findings, stage_results
from tools.pipeline_report import annotations, read_controls

ROOT = Path(__file__).parents[1]
FULL = {
    "start": "Switch between Now, the 24-hour graph and the 7-day forecast",
    "encoder": "Scroll through the next 7 days",
    "ok": "Refresh the forecast",
    "back": "Exit the app",
}


def base() -> dict:
    """A valid manifest without `controls`."""
    return {
        "sourcecode": {
            "type": "git",
            "location": {
                "origin": "https://github.com/busy-app/clock.git",
                "commit_sha": "a" * 40,
            },
        },
        "category": "clocks",
        "short_description": "A small clock for the bar",
        "description": "@README.md",
        "changelog": "Initial release",
        "screenshots": ["screenshots/1.png"],
    }


def manifest(tmp_path: Path, **extra: object) -> Path:
    """Write the manifest at a valid application path."""
    path = tmp_path / "applications" / "app.busy.clock" / "manifest.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({**base(), **extra}, sort_keys=False))
    return path


def ids(findings: list[dict]) -> set[str]:
    """Check ids of the findings."""
    return {item["id"] for item in findings}


@pytest.mark.parametrize(
    "controls",
    [
        FULL,
        {"back": "Exit the app"},
        {},
        {"start": "", "ok": "   "},
        {"start": "x" * 120, "back": "ab"},
        {"start": "two\nlines"},
    ],
)
def test_valid_controls_pass(tmp_path: Path, controls: dict) -> None:
    """Full, partial, empty and blank descriptions are fine."""
    assert validate(manifest(tmp_path, controls=controls)) == []


def test_manifest_without_controls_passes(tmp_path: Path) -> None:
    """The field is optional."""
    assert validate(manifest(tmp_path)) == []


@pytest.mark.parametrize(
    ("controls", "check_id"),
    [
        ({"menu": "Open the menu"}, "manifest_schema"),
        ({"start": 5}, "manifest_schema"),
        ({"start": ["a"]}, "manifest_schema"),
        (None, "manifest_schema"),
        ("start", "manifest_schema"),
        ({"start": "x"}, "controls_text"),
        ({"start": "x" * 121}, "controls_text"),
        ({"start": " x "}, "controls_text"),
        ({"start": "@README.md"}, "controls_text"),
        ({"back": "bad\rtext"}, "controls_text"),
    ],
)
def test_bad_controls_fail(tmp_path: Path, controls: object, check_id: str) -> None:
    """Unknown keys and wrong types are the schema's; texts are `controls_text`."""
    findings = validate(manifest(tmp_path, controls=controls))
    assert check_id in ids(findings)
    assert all(blocks(item["id"], item["result"]) for item in findings)


def test_length_is_in_the_message(tmp_path: Path) -> None:
    """The author sees which button and how long it is."""
    findings = validate(manifest(tmp_path, controls={"ok": "x" * 121}))
    assert "controls.ok is 121 characters" in findings[0]["detail"]


def test_missing_controls_is_a_note_that_never_blocks(tmp_path: Path) -> None:
    """No field: a non-blocking note. A field, even an empty one: no note."""
    assert not REGISTRY["controls_missing"].required
    without = manifest_findings(manifest(tmp_path), "", "app.busy.clock")
    assert "controls_missing" in ids(without)
    assert not any(blocks(item["id"], item["result"]) for item in without)
    for controls in ({}, {"start": ""}, FULL):
        path = manifest(tmp_path, controls=controls)
        assert "controls_missing" not in ids(
            manifest_findings(path, "", "app.busy.clock")
        )


def test_note_is_shown_but_is_neither_warning_nor_annotation() -> None:
    """The comment has a Note section; the verdict stays clean; no annotation."""
    findings = [outcome("controls_missing")]
    assert verdict(findings) == "pass"
    body = render_comment(findings)
    assert "✅ Passed" in body and "### Note" in body and "`controls`" in body
    assert "12 checks passed" in body and "How to use" in body
    assert annotations(findings, "applications/a/manifest.yml") == []
    assert "### Note" not in render_comment([])


def test_reviewer_sees_button_texts_escaped() -> None:
    """The texts are in the reviewer section; markup and table breaks are neutralised."""
    controls = {"start": "Press <b>now</b> | `x`\n## fake", "ok": ""}
    body = render_comment([], controls=controls)
    assert "### For the reviewer" in body
    assert (
        "- **start:** Press &lt;b&gt;now&lt;/b&gt; &#124; &#96;x&#96; &#35;&#35; fake"
        in body
    )
    assert "- **ok:** _not described_" in body
    assert "<b>" not in body and "\n## fake" not in body
    assert "Button descriptions" not in render_comment([])


def test_links_mentions_and_images_in_button_texts_are_inert() -> None:
    """The reviewer section cannot carry a link, an image or a mention."""
    text = "see [docs](https://evil.example) cc @org/team ![x](https://t.example/p.png) **ok**"
    body = render_comment([], controls={"ok": text})
    line = next(row for row in body.splitlines() if row.startswith("- **ok:**"))
    for markup in ("[", "](", "@", "![", "**ok**", "https://"):
        assert markup not in line.removeprefix("- **ok:**")


def test_stage_results_carry_controls_for_the_report(tmp_path: Path) -> None:
    """Normalised texts go to results.json; no field gives None."""
    result = stage_results(
        None,
        "app.busy.clock",
        manifest=manifest(tmp_path, controls={"start": "  Switch  ", "ok": ""}),
    )
    assert result["controls"] == {"start": "Switch", "ok": ""}
    path = tmp_path / "results.json"
    path.write_text(json.dumps(result))
    assert read_controls(path) == {"start": "Switch", "ok": ""}
    result = stage_results(None, "app.busy.clock", manifest=manifest(tmp_path))
    assert result["controls"] is None


def test_read_controls_drops_unexpected_data(tmp_path: Path) -> None:
    """Unknown keys, non-strings and huge texts from the results are not shown."""
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {"controls": {"start": "ok", "menu": "x", "ok": 3, "back": "y" * 2000}}
        )
    )
    assert read_controls(path) == {"start": "ok"}
    path.write_text(json.dumps({"controls": ["x"]}))
    assert read_controls(path) is None


def test_normalize_trims_and_keeps_only_given_keys() -> None:
    """Texts are trimmed; nothing is invented; no field is None."""
    assert normalize_controls({}) is None
    assert normalize_controls({"controls": {}}) == {}
    assert normalize_controls(
        {"controls": {"back": " Exit ", "start": "A\nB", "ok": "  "}}
    ) == {"start": "A\nB", "ok": "", "back": "Exit"}


def notice(tmp_path: Path, resolved_extra: dict) -> dict:
    """The notice data of a minimal build with the given resolved fields."""
    (tmp_path / "media").mkdir()
    for name in ("screen.png", "icon.png"):
        (tmp_path / "media" / name).write_bytes(name.encode())
    (tmp_path / "sources.tar.gz").write_bytes(b"s")
    (tmp_path / "package.tgz").write_bytes(b"p")
    out = tmp_path / "out"
    out.mkdir()
    resolved = {
        "category": "clocks",
        "short_description": "A small clock for the bar",
        "description": "d" * 50,
        "changelog": "Initial release",
        "toolchain": "0.2.1",
        "appmeta": {
            "id": "app.busy.clock",
            "name": "Clock",
            "version": "1.0.0",
            "api_version": "27.14.0",
        },
        **resolved_extra,
    }
    return notice_data(
        tmp_path,
        out,
        resolved,
        {"origin": "https://github.com/busy-app/clock", "commit_sha": "a" * 40},
        ("author", 7, "b" * 40, "c" * 40, "reviewer", None),
        (
            tmp_path / "package.tgz",
            ["screen.png"],
            [],
            tmp_path / "media" / "icon.png",
            tmp_path / "none.png",
        ),
    )


def notify_errors(data: dict) -> list[str]:
    """Errors of a payload against the repository copy of `notify.schema.json`."""
    schema = json.loads((ROOT / "schema" / "notify.schema.json").read_text())
    return [e.message for e in Draft202012Validator(schema).iter_errors(data)]


def test_notice_sends_normalised_controls_only_when_present(tmp_path: Path) -> None:
    """With the field: trimmed texts, schema-valid. Without: no `controls` key at all."""
    (tmp_path / "a").mkdir()
    first = notice(tmp_path / "a", {"controls": {"start": " Go ", "ok": ""}})
    assert first["controls"] == {"start": "Go", "ok": ""}
    assert notify_errors(first) == []
    (tmp_path / "b").mkdir()
    second = notice(tmp_path / "b", {})
    assert "controls" not in second
    assert notify_errors(second) == []


def test_notify_schema_is_closed_for_controls(tmp_path: Path) -> None:
    """Unknown keys, non-strings and control characters do not pass the schema."""
    (tmp_path / "c").mkdir()
    data = notice(tmp_path / "c", {})
    assert notify_errors({**data, "controls": FULL}) == []
    for bad in (
        {"menu": "x"},
        {"start": 1},
        {"start": "a\rb"},
        {"start": "a\x00b"},
        {"start": "x"},
        {"start": "x" * 121},
    ):
        assert notify_errors({**data, "controls": bad})


def test_shipped_example_has_all_four_keys() -> None:
    """The example manifest shows `controls` with every key and passes validation."""
    path = ROOT / "example" / "com.example.clock" / "manifest.yml"
    controls = json.loads(path.read_text())["controls"]
    assert tuple(controls) == KEYS and all(controls.values())
    assert validate(path) == []


def test_contributing_example_has_controls_and_passes_schema(tmp_path: Path) -> None:
    """The manifest example in CONTRIBUTING lists all four keys right after `description`."""
    text = (ROOT / "CONTRIBUTING.md").read_text()
    block = re.search(r"## Manifest format\n\n```yaml\n(.*?)```", text, re.S)
    assert block is not None
    example = block.group(1)
    data = yaml.safe_load(example)
    assert tuple(data["controls"]) == KEYS
    keys = list(data)
    assert keys.index("controls") == keys.index("description") + 1
    schema = json.loads((ROOT / "schema" / "catalog-manifest.schema.json").read_text())
    filled = {
        **data,
        "sourcecode": {
            "type": "git",
            "location": {
                "origin": "https://github.com/o/r.git",
                "commit_sha": "a" * 40,
            },
        },
        "category": "clocks",
        "short_description": "A small clock for the bar",
        "changelog": "Initial release",
        "controls": FULL,
    }
    assert list(Draft202012Validator(schema).iter_errors(filled)) == []


def test_pr_template_asks_about_controls() -> None:
    """The author checklist has the item."""
    template = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text()
    assert (
        "described the buttons in `controls`, or my app does not use them" in template
    )


def test_publication_takes_controls_from_the_approved_manifest() -> None:
    """A changed `manifest.resolved.json` cannot change or add the published texts."""
    resolved = {"controls": {"start": "Tampered"}, "category": "clocks"}
    kept = with_approved_controls({"controls": {"start": "Approved"}}, resolved)
    assert kept == {"category": "clocks", "controls": {"start": "Approved"}}
    assert with_approved_controls({}, resolved) == {"category": "clocks"}
