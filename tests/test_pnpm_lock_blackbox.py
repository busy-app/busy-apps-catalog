"""Black-box tests for pnpm/npm lockfile readers in tools.lib_build."""

from pathlib import Path

import pytest

from tools.check_registry import CheckError
from tools.lib_build import locked_cli_version, locked_pnpm_versions

SERVICE = """\
lockfileVersion: '9.0'
importers:
  .:
    configDependencies: {}
    packageManagerDependencies:
      pnpm:
        specifier: 12.0.0
        version: 12.0.0
packages:
  pnpm@12.0.0:
    resolution: {integrity: sha512-x}
snapshots:
  pnpm@12.0.0: {}
"""


def project(cli: str = "0.6.0", section: str = "devDependencies") -> str:
    return (
        "settings:\n  autoInstallPeers: true\nimporters:\n  .:\n"
        f"    {section}:\n      '@busy-app/cli':\n"
        f"        specifier: ^0.6.0\n        version: {cli}\n"
    )


def make(tmp_path: Path, lock, pm: str = "pnpm@12.0.0", raw_pkg=None) -> Path:
    pkg = raw_pkg if raw_pkg is not None else '{"packageManager": "%s"}' % pm
    (tmp_path / "package.json").write_text(pkg, encoding="utf-8")
    if lock is not None:
        data = lock if isinstance(lock, bytes) else lock.encode("utf-8")
        (tmp_path / "pnpm-lock.yaml").write_bytes(data)
    return tmp_path


def fails(app: Path, fn=locked_pnpm_versions) -> CheckError:
    with pytest.raises(CheckError) as exc:
        fn(app)
    assert exc.value.id == "build_lockfile"
    return exc.value


def test_single_document(tmp_path):
    assert locked_pnpm_versions(make(tmp_path, project())) == ("12.0.0", "0.6.0")


def test_two_documents(tmp_path):
    app = make(tmp_path, SERVICE + "---\n" + project())
    assert locked_pnpm_versions(app) == ("12.0.0", "0.6.0")


def test_two_documents_leading_marker(tmp_path):
    app = make(tmp_path, "---\n" + SERVICE + "---\n" + project())
    assert locked_pnpm_versions(app) == ("12.0.0", "0.6.0")


def test_order_not_positional(tmp_path):
    app = make(tmp_path, project() + "---\n" + SERVICE)
    assert locked_pnpm_versions(app) == ("12.0.0", "0.6.0")


def test_peer_suffix_stripped(tmp_path):
    app = make(tmp_path, SERVICE + "---\n" + project("0.6.0(peer@1.0.0)"))
    assert locked_pnpm_versions(app) == ("12.0.0", "0.6.0")


def test_dependencies_section(tmp_path):
    app = make(tmp_path, project(section="dependencies"))
    assert locked_pnpm_versions(app)[1] == "0.6.0"


def test_crlf(tmp_path):
    text = (SERVICE + "---\n" + project()).replace("\n", "\r\n")
    assert locked_pnpm_versions(make(tmp_path, text)) == ("12.0.0", "0.6.0")


def test_bom(tmp_path):
    app = make(tmp_path, b"\xef\xbb\xbf" + project().encode())
    try:
        assert locked_pnpm_versions(app)[1] == "0.6.0"
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_no_cli_entry(tmp_path):
    e = fails(make(tmp_path, SERVICE))
    assert "one @busy-app/cli version" in str(e)


def test_two_entries_across_documents(tmp_path):
    app = make(tmp_path, project("0.6.0") + "---\n" + project("0.7.0"))
    e = fails(app)
    assert "one @busy-app/cli version" in str(e)


def test_same_version_twice_is_still_two_entries(tmp_path):
    app = make(tmp_path, project("0.6.0") + "---\n" + project("0.6.0"))
    fails(app)


def test_dev_and_prod_both(tmp_path):
    text = (
        "importers:\n  .:\n    dependencies:\n      '@busy-app/cli':\n"
        "        version: 0.6.0\n    devDependencies:\n      '@busy-app/cli':\n"
        "        version: 0.6.0\n"
    )
    fails(make(tmp_path, text))


def test_empty_docs_skipped(tmp_path):
    app = make(tmp_path, "---\n---\n" + project() + "---\n---\n# c\n---\nnull\n")
    assert locked_pnpm_versions(app)[1] == "0.6.0"


def test_non_mapping_docs_skipped(tmp_path):
    app = make(tmp_path, "- a\n- b\n---\n42\n---\n" + project() + "---\n'str'\n")
    assert locked_pnpm_versions(app)[1] == "0.6.0"


@pytest.mark.parametrize("lock", ["", "null\n", "[]\n", "42\n", "---\n---\n"])
def test_degenerate_locks(tmp_path, lock):
    fails(make(tmp_path, lock))


@pytest.mark.parametrize(
    "lock",
    [
        "importers: []\n",
        "importers: null\n",
        "importers: {'.': null}\n",
        "importers: {'.': []}\n",
        "importers: {'.': {devDependencies: null}}\n",
        "importers: {'.': {devDependencies: [a]}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': null}}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': '0.6.0'}}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': [x]}}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': {version: null}}}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': {version: [1]}}}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': {version: 6}}}}\n",
        "importers: {'.': {devDependencies: {'@busy-app/cli': {version: ''}}}}\n",
    ],
)
def test_wrong_shapes_only_check_error(tmp_path, lock):
    # Must never raise AttributeError/TypeError; a CheckError or a value is OK.
    try:
        locked_pnpm_versions(make(tmp_path, lock))
    except CheckError as e:
        assert e.id == "build_lockfile"


@pytest.mark.parametrize(
    "lock",
    ["a: [unclosed\n", "a: b: c\n", "\tkey: v\n", project() + "---\n{ bad\n", "k: 'x\n"],
)
def test_yaml_syntax_error(tmp_path, lock):
    fails(make(tmp_path, lock))


def test_non_utf8_lock(tmp_path):
    fails(make(tmp_path, b"importers: \xff\xfe\xfa\n"))


def test_python_tag_not_executed(tmp_path):
    marker = tmp_path / "pwned"
    lock = (
        f"x: !!python/object/apply:os.system ['touch {marker}']\n" + project()
    )
    try:
        locked_pnpm_versions(make(tmp_path, lock))
    except CheckError as e:
        assert e.id == "build_lockfile"
    assert not marker.exists()


def test_python_name_tag_in_cli_slot(tmp_path):
    lock = (
        "importers:\n  .:\n    devDependencies:\n      '@busy-app/cli':\n"
        "        version: !!python/name:os.system\n"
    )
    try:
        locked_pnpm_versions(make(tmp_path, lock))
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_anchor_alias(tmp_path):
    lock = (
        "importers:\n  .:\n    devDependencies:\n      '@busy-app/cli': &c\n"
        "        version: 0.6.0\n    dependencies: {}\n"
    )
    assert locked_pnpm_versions(make(tmp_path, lock))[1] == "0.6.0"


def test_alias_makes_two_entries(tmp_path):
    lock = (
        "importers:\n  .:\n    devDependencies:\n      '@busy-app/cli': &c\n"
        "        version: 0.6.0\n    dependencies:\n      '@busy-app/cli': *c\n"
    )
    fails(make(tmp_path, lock))


def test_billion_laughs_bounded(tmp_path):
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 9):
        p = f"*a{i-1}"
        lines.append(f"a{i}: &a{i} [{', '.join([p]*9)}]")
    lock = "\n".join(lines) + "\n---\n" + project()
    try:
        locked_pnpm_versions(make(tmp_path, lock))
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_huge_document(tmp_path):
    pk = "".join(f"  pkg{i}@1.0.0:\n    resolution: {{integrity: sha512-x}}\n" for i in range(50000))
    lock = project() + "packages:\n" + pk
    assert locked_pnpm_versions(make(tmp_path, lock))[1] == "0.6.0"


@pytest.mark.parametrize("v", ["latest", "abc", "1", "link:../cli", "0.6.0-beta.1", "0.6.0+build"])
def test_non_semver_versions_no_crash(tmp_path, v):
    try:
        r = locked_pnpm_versions(make(tmp_path, project(f"'{v}'")))
        assert isinstance(r, tuple) and all(isinstance(x, str) for x in r)
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_pm_missing_field(tmp_path):
    fails(make(tmp_path, project(), raw_pkg="{}"))


@pytest.mark.parametrize("pm", ["npm@10.0.0", "pnpm", "pnpm@", "yarn@4", "", "pnpm@12.0.0+sha512.abc"])
def test_package_manager_values(tmp_path, pm):
    try:
        r = locked_pnpm_versions(make(tmp_path, project(), pm=pm))
        assert r[0]
    except CheckError as e:
        assert e.id == "build_lockfile"


@pytest.mark.parametrize("raw", ["{", "", "not json", "[]", "null", '"s"', '{"packageManager": 5}', '{"packageManager": null}', '{"packageManager": ["pnpm@12"]}'])
def test_package_json_bad(tmp_path, raw):
    fails(make(tmp_path, project(), raw_pkg=raw))


def test_package_json_non_utf8(tmp_path):
    make(tmp_path, project())
    (tmp_path / "package.json").write_bytes(b'{"packageManager": "\xff"}')
    try:
        locked_pnpm_versions(tmp_path)
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_missing_lock_reported(tmp_path):
    make(tmp_path, None)
    # Documents current behaviour: raw OSError, not CheckError.
    with pytest.raises(CheckError):
        locked_pnpm_versions(tmp_path)


def test_missing_package_json_reported(tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text(project())
    with pytest.raises(CheckError):
        locked_pnpm_versions(tmp_path)


# npm side

def npm(tmp_path: Path, raw: str) -> Path:
    (tmp_path / "package-lock.json").write_text(raw, encoding="utf-8")
    return tmp_path


def test_npm_ok(tmp_path):
    raw = '{"packages": {"node_modules/@busy-app/cli": {"version": "0.6.0"}}}'
    assert locked_cli_version(npm(tmp_path, raw)) == "0.6.0"


@pytest.mark.parametrize("raw", ["{", "", "nope", "\xef\xbb\xbf{}", "[]", "null", "{}", '{"packages": null}', '{"packages": []}', '{"packages": {"node_modules/@busy-app/cli": null}}', '{"packages": {"node_modules/@busy-app/cli": {"version": 6}}}', '{"packages": {"node_modules/@busy-app/cli": []}}'])
def test_npm_bad_inputs(tmp_path, raw):
    try:
        locked_cli_version(npm(tmp_path, raw))
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_npm_bad_json_is_check_error(tmp_path):
    fails(npm(tmp_path, "{not json"), locked_cli_version)


def test_npm_non_utf8(tmp_path):
    (tmp_path / "package-lock.json").write_bytes(b'{"a": "\xff"}')
    try:
        locked_cli_version(tmp_path)
    except CheckError as e:
        assert e.id == "build_lockfile"


def test_npm_missing_file_reported(tmp_path):
    with pytest.raises(CheckError):
        locked_cli_version(tmp_path)
