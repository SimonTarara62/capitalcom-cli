"""Tests for tools/release_tools.py (tag check, release notes, checksums)."""

import hashlib
from pathlib import Path

import pytest

import capital_cli
from tools.release_tools import check_tag, kind, main, package_version, release_notes, sha256sums

ROOT = Path(__file__).resolve().parents[1]

NOTES = (
    "# Changelog\n\n## [Unreleased]\n\n## [0.8.2] - 2026-12-20\n\n### Fixed\n- One.\n\n"
    "## [0.8.1] - 2026-12-13\n\n- Old.\n"
)


def write_package(root: Path, version: str) -> None:
    package = root / "capital_cli"
    package.mkdir()
    (package / "__init__.py").write_text(
        f'"""Doc."""\n__version__ = "{version}"\n', encoding="utf-8"
    )


def test_kind():
    assert (kind("0.8.2"), kind("0.8.2rc1")) == ("final", "candidate")


@pytest.mark.parametrize(
    "bad", ["0.8", "0.8.2-rc1", "0.8.2rc01", "0.08.2", "0.8.2rc", "0.8.2.1", "0.8.2\n", ""]
)
def test_kind_refuses(bad):
    with pytest.raises(ValueError, match="unsupported version"):
        kind(bad)


def test_check_tag_accepts_a_final_tag_on_main(tmp_path):
    write_package(tmp_path, "0.8.2")
    assert check_tag("v0.8.2", tmp_path, on_main=True) == "final"


def test_check_tag_accepts_a_candidate_off_main(tmp_path):
    write_package(tmp_path, "0.8.2rc1")
    assert check_tag("v0.8.2rc1", tmp_path, on_main=False) == "candidate"


def test_check_tag_refuses_a_tag_without_v(tmp_path):
    write_package(tmp_path, "0.8.2")
    with pytest.raises(ValueError, match="must start with 'v'"):
        check_tag("0.8.2", tmp_path, on_main=True)


def test_check_tag_refuses_another_version(tmp_path):
    write_package(tmp_path, "0.8.1")
    with pytest.raises(
        ValueError, match="v0.8.2 does not match: capital_cli/__init__.py has 0.8.1"
    ):
        check_tag("v0.8.2", tmp_path, on_main=True)


def test_check_tag_refuses_a_final_tag_off_main(tmp_path):
    write_package(tmp_path, "0.8.2")
    with pytest.raises(ValueError, match="must point at a commit on origin/main"):
        check_tag("v0.8.2", tmp_path, on_main=False)


def test_package_version_is_the_imported_one():
    assert package_version(ROOT) == capital_cli.__version__


def test_release_notes_are_the_section_of_the_version():
    assert release_notes(NOTES, "0.8.2") == "### Fixed\n- One."


def test_candidate_notes_say_so_and_use_the_final_section():
    text = release_notes(NOTES, "0.8.2rc3")
    assert text.startswith(
        "Release candidate 3 of 0.8.2, published to test the release pipeline. "
        "Not for production use."
    )
    assert text.endswith("- One.")


@pytest.mark.parametrize(
    "changelog",
    ["# Changelog\n", "## [0.8.2] - 2026-12-20\n\n## [0.8.1] - 2026-12-13\n- Old.\n"],
)
def test_release_notes_refuse_a_missing_or_empty_section(changelog):
    with pytest.raises(ValueError, match="no notes for version 0.8.2"):
        release_notes(changelog, "0.8.2")


def test_release_notes_of_the_last_section_stop_at_the_link_list():
    changelog = (
        "## [0.8.2] - 2026-12-20\n\n- One.\n\n"
        "[0.8.2]: https://example.invalid/compare/v0.8.1...v0.8.2\n"
    )
    assert release_notes(changelog, "0.8.2") == "- One."


def test_sha256sums_sorts_by_name_and_matches_hashlib(tmp_path):
    (tmp_path / "sub").mkdir()
    b = tmp_path / "sub" / "b.whl"
    a = tmp_path / "a.tar.gz"
    b.write_bytes(b"bbb")
    a.write_bytes(b"aaa")
    expected = (
        f"{hashlib.sha256(b'aaa').hexdigest()}  a.tar.gz\n"
        f"{hashlib.sha256(b'bbb').hexdigest()}  b.whl\n"
    )
    assert sha256sums([b, a]) == expected


def test_main_reports_an_error_on_stderr(capsys):
    assert main(["check-tag", "nope"]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert captured.out == ""
