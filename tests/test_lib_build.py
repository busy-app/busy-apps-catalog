"""Tests for lock-file driven build execution."""

import io
import json
import tarfile
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from tools.check_registry import CheckError
from tools.lib_build import (
    locked_cli_version,
    locked_pnpm_versions,
    run_build,
    run_pnpm_build,
    run_npm_build,
    validate_main_script,
)


def test_npm_build_uses_lock_and_disables_scripts(tmp_path: Path) -> None:
    """
    Use the pinned CLI and suppress npm lifecycle scripts.

    Fake subprocesses ensure no third-party code executes during the test.
    """
    app = tmp_path / "app"
    app.mkdir()
    (app / "package-lock.json").write_text(
        json.dumps({"packages": {"node_modules/@busy-app/cli": {"version": "0.2.3"}}})
    )
    executable = app / "node_modules" / ".bin" / "busy-cli"
    executable.parent.mkdir(parents=True)
    executable.write_text("fixture")
    with patch(
        "tools.lib_build.subprocess.run", return_value=CompletedProcess([], 0)
    ) as run:
        assert run_npm_build(app, tmp_path) == "0.2.3"
    assert run.call_args_list[0].args[0] == ["npm", "ci", "--ignore-scripts"]
    command = run.call_args_list[1].args[0]
    assert command[-2:] == ["/work/node_modules/.bin/busy-cli", "build"]
    assert command[command.index("--network") + 1] == "none"
    assert "--read-only" in command and "--cap-drop" in command
    assert "GITHUB_TOKEN" not in run.call_args_list[0].kwargs["env"]


def test_missing_cli_version_fails(tmp_path: Path) -> None:
    """
    Reject a lock file that does not pin the build tool.

    This fails before running npm or app-provided code.
    """
    (tmp_path / "package-lock.json").write_text('{"packages": {}}')
    with pytest.raises(ValueError):
        locked_cli_version(tmp_path)


def test_pnpm_uses_frozen_lock_without_hooks(tmp_path: Path) -> None:
    """
    Resolve pinned pnpm and CLI versions and disable all install hooks.

    The fake executor keeps the test independent of network and npm packages.
    """
    (tmp_path / "package.json").write_text('{"packageManager":"pnpm@10.33.0"}')
    (tmp_path / "pnpm-lock.yaml").write_text(
        "importers:\n  .:\n    devDependencies:\n      '@busy-app/cli':\n        version: 0.2.1(peer@1.0.0)\n"
    )
    executable = tmp_path / "node_modules" / ".bin" / "busy-cli"
    executable.parent.mkdir(parents=True)
    executable.write_text("fixture")
    results = [
        CompletedProcess([], 0, stdout="10.33.0\n"),
        CompletedProcess([], 0),
        CompletedProcess([], 0),
    ]
    with patch("tools.lib_build.subprocess.run", side_effect=results) as run:
        assert run_build(tmp_path, tmp_path) == "0.2.1"
    assert run.call_args_list[1].args[0] == [
        "npx",
        "--yes",
        "--package=pnpm@10.33.0",
        "pnpm",
        "install",
        "--frozen-lockfile",
        "--ignore-scripts",
        "--ignore-pnpmfile",
    ]
    assert "GITHUB_TOKEN" not in run.call_args_list[1].kwargs["env"]
    (tmp_path / "package-lock.json").write_text("{}")
    with pytest.raises(ValueError, match="exactly one"):
        run_build(tmp_path, tmp_path)


@pytest.mark.parametrize(
    ("source", "chunk", "error"),
    [
        (
            b"import {x} from './chunk.js'; export default x;",
            b"export const x = 1;",
            None,
        ),
        (b"export const = ;", None, "invalid module syntax"),
        (b"import '../../outside.js';", None, "invalid or missing import"),
        (b"import './missing.js';", None, "invalid or missing import"),
        (b"import '/absolute.js';", None, "invalid or missing import"),
    ],
)
def test_module_package_syntax_and_imports(
    tmp_path: Path, source: bytes, chunk: bytes | None, error: str | None
) -> None:
    """
    Parse real ESM modules without evaluation and reject broken import paths.

    Multiple files are supported while scripts outside the package cannot be loaded.
    """
    package = tmp_path / "package.tgz"
    files = {"app.busy.clock/scripts/main.js": source}
    if chunk is not None:
        files["app.busy.clock/scripts/chunk.js"] = chunk
    with tarfile.open(package, "w:gz", format=tarfile.USTAR_FORMAT) as archive:
        for name, payload in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    if error:
        with pytest.raises(ValueError, match=error):
            validate_main_script(package, "app.busy.clock")
    else:
        validate_main_script(package, "app.busy.clock")


FIXTURES = Path(__file__).parent / "fixtures" / "pnpm"
SERVICE_DOCUMENT = """---
lockfileVersion: '9.0'
importers:
  .:
    configDependencies: {}
    packageManagerDependencies:
      pnpm: {specifier: 12.26.0, version: 12.26.0}
"""


def pnpm_app(tmp_path: Path, lock: str, manager: str = "pnpm@12.26.0") -> Path:
    """An app folder with a pinned package manager and the given pnpm-lock.yaml."""
    (tmp_path / "package.json").write_text(json.dumps({"packageManager": manager}))
    (tmp_path / "pnpm-lock.yaml").write_text(lock)
    return tmp_path


def project_document(version: str = "0.6.0", section: str = "devDependencies") -> str:
    """The project's own lock document pinning the CLI."""
    return (
        f"---\nlockfileVersion: '9.0'\nimporters:\n  .:\n    {section}:\n"
        f"      '@busy-app/cli':\n        specifier: ^0.6.0\n        version: {version}\n"
    )


def test_pnpm12_two_document_lock_gives_both_versions(tmp_path: Path) -> None:
    """The real pnpm 12 lock of busybar-timer (trimmed): the service document adds nothing."""
    lock = (FIXTURES / "pnpm12-two-documents.yaml").read_text()
    assert lock.count("\n---\n") + lock.startswith("---") >= 2
    assert locked_pnpm_versions(pnpm_app(tmp_path, lock)) == ("12.26.0", "0.6.0")


def test_pnpm12_order_of_documents_does_not_matter(tmp_path: Path) -> None:
    """The project document may come first: nothing picks a document by position."""
    lock = project_document() + SERVICE_DOCUMENT
    assert locked_pnpm_versions(pnpm_app(tmp_path, lock)) == ("12.26.0", "0.6.0")


def test_single_document_lock_works_as_before(tmp_path: Path) -> None:
    """pnpm 9 to 11 write one document, with or without a leading separator."""
    for lock in (project_document(), project_document().removeprefix("---\n")):
        assert locked_pnpm_versions(pnpm_app(tmp_path, lock, "pnpm@10.33.0")) == (
            "10.33.0",
            "0.6.0",
        )
    peer = project_document("0.6.0(peer@1.0.0)")
    assert locked_pnpm_versions(pnpm_app(tmp_path, peer))[1] == "0.6.0"


@pytest.mark.parametrize("second", ["0.6.0", "0.7.1"])
def test_cli_in_both_documents_is_refused(tmp_path: Path, second: str) -> None:
    """The same or another version in two documents is not exactly one version."""
    lock = project_document("0.6.0") + project_document(second, "dependencies")
    with pytest.raises(CheckError, match="one @busy-app/cli version") as caught:
        locked_pnpm_versions(pnpm_app(tmp_path, lock))
    assert caught.value.id == "build_lockfile"


def test_service_document_alone_is_refused(tmp_path: Path) -> None:
    """No project document: the CLI is not pinned at all."""
    with pytest.raises(CheckError, match="must pin one @busy-app/cli version"):
        locked_pnpm_versions(pnpm_app(tmp_path, SERVICE_DOCUMENT))


@pytest.mark.parametrize("tail", ["---\n", "---\n---\n", "\n---\n# nothing\n", "...\n"])
def test_empty_documents_do_not_break_reading(tmp_path: Path, tail: str) -> None:
    """A trailing or empty document is skipped."""
    lock = SERVICE_DOCUMENT + project_document() + tail
    assert locked_pnpm_versions(pnpm_app(tmp_path, lock)) == ("12.26.0", "0.6.0")


@pytest.mark.parametrize(
    "lock",
    [
        "a: [unclosed",
        "importers: {.: x",
        "\t- bad: tab",
        "a: b: c",
        "--- !!python/object:os.system {}\n",
    ],
)
def test_broken_yaml_is_a_lockfile_failure_not_a_traceback(
    tmp_path: Path, lock: str
) -> None:
    """Unreadable YAML gives `build_lockfile`, not a YAMLError (and no code runs)."""
    with pytest.raises(CheckError) as caught:
        locked_pnpm_versions(pnpm_app(tmp_path, lock))
    assert caught.value.id == "build_lockfile" and "YAML" in str(caught.value)


@pytest.mark.parametrize(
    "lock",
    [
        "",
        "[]",
        "42",
        "importers: []",
        "importers: {.: []}",
        "importers: {.: {devDependencies: [1]}}",
        "importers: {.: {devDependencies: {'@busy-app/cli': 5}}}",
        "importers: {.: {devDependencies: {'@busy-app/cli': {version: 6}}}}",
    ],
)
def test_odd_but_valid_yaml_is_an_unpinned_cli(tmp_path: Path, lock: str) -> None:
    """Valid YAML of the wrong shape is refused with the pin message, never an AttributeError."""
    with pytest.raises(CheckError, match="must pin one @busy-app/cli version"):
        locked_pnpm_versions(pnpm_app(tmp_path, lock))


def test_broken_json_files_are_lockfile_failures(tmp_path: Path) -> None:
    """A bad package.json or package-lock.json gives `build_lockfile`, not a JSONDecodeError."""
    (tmp_path / "package.json").write_text("{bad")
    (tmp_path / "pnpm-lock.yaml").write_text(project_document())
    with pytest.raises(CheckError) as caught:
        locked_pnpm_versions(tmp_path)
    assert caught.value.id == "build_lockfile" and "package.json" in str(caught.value)
    (tmp_path / "package-lock.json").write_text("{bad")
    with pytest.raises(CheckError) as caught:
        locked_cli_version(tmp_path)
    assert caught.value.id == "build_lockfile"
    for body in ("[]", "null", '"x"'):
        (tmp_path / "package-lock.json").write_text(body)
        with pytest.raises(CheckError, match="must pin"):
            locked_cli_version(tmp_path)
        (tmp_path / "package.json").write_text(body)
        with pytest.raises(CheckError, match="pin the pnpm version"):
            locked_pnpm_versions(tmp_path)


def test_two_document_lock_reaches_the_frozen_install(tmp_path: Path) -> None:
    """The build runs the same pinned `npx` install on a pnpm 12 lock, and the lock is not rewritten."""
    lock = (FIXTURES / "pnpm12-two-documents.yaml").read_text()
    app = pnpm_app(tmp_path, lock)
    executable = app / "node_modules" / ".bin" / "busy-cli"
    executable.parent.mkdir(parents=True)
    executable.write_text("fixture")
    results = [
        CompletedProcess([], 0, stdout="12.26.0\n"),
        CompletedProcess([], 0),
        CompletedProcess([], 0),
    ]
    with patch("tools.lib_build.subprocess.run", side_effect=results) as run:
        assert run_pnpm_build(app, tmp_path) == "0.6.0"
    assert "--package=pnpm@12.26.0" in run.call_args_list[1].args[0]
    assert "--frozen-lockfile" in run.call_args_list[1].args[0]
    assert (app / "pnpm-lock.yaml").read_text() == lock


def test_missing_files_and_deep_nesting_are_lockfile_failures(tmp_path: Path) -> None:
    """No package.json, a lock that is a folder, or absurd nesting: `build_lockfile`, no traceback."""
    (tmp_path / "pnpm-lock.yaml").write_text(project_document())
    with pytest.raises(CheckError) as caught:
        locked_pnpm_versions(tmp_path)
    assert caught.value.id == "build_lockfile"
    (tmp_path / "package.json").write_text('{"packageManager":"pnpm@12.26.0"}')
    (tmp_path / "pnpm-lock.yaml").unlink()
    (tmp_path / "pnpm-lock.yaml").mkdir()
    with pytest.raises(CheckError):
        locked_pnpm_versions(tmp_path)
    (tmp_path / "pnpm-lock.yaml").rmdir()
    (tmp_path / "pnpm-lock.yaml").write_text("[" * 200_000)
    with pytest.raises(CheckError) as caught:
        locked_pnpm_versions(tmp_path)
    assert caught.value.id == "build_lockfile"
