"""Tests for license recognition by the commit's tree, without network."""

from pathlib import Path

import pytest

from tools.check_registry import CheckError
from tools.lib_license import check_license, detect

TEXTS = Path(__file__).parent / "licenses"
# Unchanged texts from spdx/license-list-data, named by our SPDX ids.
FULL = TEXTS / "full"


@pytest.mark.parametrize("spdx", ["MIT", "Apache-2.0", "GPL-3.0", "BSD-3-Clause"])
def test_real_texts_are_recognised(spdx: str) -> None:
    """Standard texts give their SPDX id."""
    assert detect((TEXTS / f"{spdx}.txt").read_text()) == spdx


def test_other_texts_are_not_recognised() -> None:
    """Proprietary, altered and commercial-use-restricted texts are not recognised."""
    mit = (TEXTS / "MIT.txt").read_text()
    assert detect("All rights reserved. Do not copy.") is None
    assert detect(mit.replace("without restriction", "for personal use only")) is None
    assert (
        detect(
            mit
            + "\nThis software may not be used for commercial purposes (non-commercial)."
        )
        is None
    )
    assert detect("") is None


@pytest.mark.parametrize("path", sorted(FULL.glob("*.txt")), ids=lambda path: path.stem)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_full_standard_texts_are_recognised(path: Path, newline: str) -> None:
    """Whole texts, with the sentences that hold red-flag words (GPL 6c and 3c, Unlicense)."""
    text = path.read_text(encoding="utf-8").replace("\n", newline)
    assert detect(text) == path.stem


def test_every_allowed_license_has_a_full_text() -> None:
    """A new rule comes with its full text, so a red flag in it cannot hide."""
    from tools.lib_license import ALLOWED

    assert {path.stem for path in FULL.glob("*.txt")} == ALLOWED


@pytest.mark.parametrize(
    ("spdx", "added"),
    [
        ("GPL-3.0", "This program may be used noncommercially only."),
        ("MIT", "This alternative is allowed only for noncommercial distribution."),
        (
            "MIT",
            "(This alternative is allowed only for noncommercial distribution and only if "
            "you received the program in object code or executable form with such an "
            "offer, in accord with Subsection b above.)",
        ),
    ],
)
def test_restrictions_added_to_a_standard_text_count(spdx: str, added: str) -> None:
    """A standard sentence is exempt only in its own license and only as a whole."""
    text = (FULL / f"{spdx}.txt").read_text(encoding="utf-8")
    assert detect(text) == spdx
    assert detect(text + "\n" + added + "\n") is None


def test_an_altered_standard_sentence_counts() -> None:
    """Changing the exempt Unlicense sentence brings the red flag back."""
    text = (FULL / "Unlicense.txt").read_text(encoding="utf-8")
    altered = text.replace(
        "commercial or non-commercial, and by any means",
        "non-commercial use only, by any means",
    )
    assert altered != text
    assert detect(altered) is None


@pytest.mark.parametrize(
    ("gpl", "lesser", "name"),
    [("GPL-3.0", "LGPL-3.0", "COPYING.LESSER"), ("GPL-2.0", "LGPL-2.1", "COPYING.LIB")],
)
def test_lgpl_next_to_the_gpl_text_is_the_lgpl(
    tmp_path: Path, gpl: str, lesser: str, name: str
) -> None:
    """GNU projects ship COPYING (the GPL) with the LGPL; the license is the LGPL."""
    (tmp_path / "COPYING").write_text((FULL / f"{gpl}.txt").read_text(encoding="utf-8"))
    (tmp_path / name).write_text((FULL / f"{lesser}.txt").read_text(encoding="utf-8"))
    assert check_license(tmp_path, tmp_path) == lesser
    (tmp_path / name).unlink()
    assert check_license(tmp_path, tmp_path) == gpl


def test_files_are_searched_in_the_application_directory_and_root(
    tmp_path: Path,
) -> None:
    """`LICENSE.md` in the subdir and `COPYING` in the root both count; none is an error."""
    root = tmp_path
    source = root / "app"
    source.mkdir()
    with pytest.raises(CheckError) as error:
        check_license(root, source)
    assert error.value.id == "license"
    (source / "LICENSE.md").write_text((TEXTS / "MIT.txt").read_text())
    assert check_license(root, source) == "MIT"
    (source / "LICENSE.md").unlink()
    (root / "COPYING").write_text((TEXTS / "GPL-3.0.txt").read_text())
    assert check_license(root, source) == "GPL-3.0"
    (root / "COPYING").write_text("proprietary")
    assert check_license(root, source) is None


def test_symlinked_license_is_ignored(tmp_path: Path) -> None:
    """A symlink named LICENSE is not read."""
    (tmp_path / "real.txt").write_text((TEXTS / "MIT.txt").read_text())
    (tmp_path / "LICENSE").symlink_to(tmp_path / "real.txt")
    with pytest.raises(CheckError):
        check_license(tmp_path, tmp_path)
