"""Release tools: check a release tag, write release notes, checksum files.

Usage:
  python tools/release_tools.py check-tag TAG
  python tools/release_tools.py notes VERSION
  python tools/release_tools.py sums FILE...

Standard library only. The only subprocess is ``git merge-base``.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r"((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))(?:rc(0|[1-9]\d*))?")
LINK_LINE_RE = re.compile(r"^\[[^\]]+\]: ")


def _parse(version: str) -> re.Match[str]:
    match = VERSION_RE.fullmatch(version)
    if not match:
        raise ValueError(f"unsupported version {version!r}: expected N.N.N or N.N.NrcN")
    return match


def kind(version: str) -> str:
    return "candidate" if _parse(version).group(2) is not None else "final"


def package_version(root: Path) -> str:
    """The version in capital_cli/__init__.py, read as text (the package is not imported)."""
    text = (root / "capital_cli" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    if not match:
        raise ValueError("no __version__ in capital_cli/__init__.py")
    return match.group(1)


def check_tag(tag: str, root: Path, on_main: bool) -> str:
    if not tag.startswith("v"):
        raise ValueError(f"tag {tag!r} must start with 'v'")
    version = tag[1:]
    tag_kind = kind(version)
    have = package_version(root)
    if have != version:
        raise ValueError(f"tag {tag} does not match: capital_cli/__init__.py has {have}")
    if tag_kind == "final" and not on_main:
        raise ValueError(f"final tag {tag} must point at a commit on origin/main")
    return tag_kind


def release_notes(changelog: str, version: str) -> str:
    match = _parse(version)
    base, number = match.group(1), match.group(2)
    body: list[str] | None = None
    for line in changelog.splitlines():
        if body is None:
            if line.startswith(f"## [{base}] - "):
                body = []
        elif line.startswith("## [") or LINK_LINE_RE.match(line):
            break
        else:
            body.append(line)
    text = "\n".join(body).strip("\n") if body is not None else ""
    if not text.strip():
        raise ValueError(f"CHANGELOG.md has no notes for version {base}")
    if number is not None:
        text = (
            f"Release candidate {number} of {base}, published to test the release pipeline. "
            f"Not for production use.\n\n{text}"
        )
    return text


def sha256sums(files: list[Path]) -> str:
    ordered = sorted(files, key=lambda p: p.name)
    return "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in ordered)


def _on_main() -> bool:
    cmd = ["git", "merge-base", "--is-ancestor", "HEAD", "origin/main"]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode in (0, 1):
        return result.returncode == 0
    raise ValueError(f"git merge-base failed: {result.stderr.strip()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-tag").add_argument("tag")
    sub.add_parser("notes").add_argument("version")
    sub.add_parser("sums").add_argument("files", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "check-tag":
            out = check_tag(args.tag, ROOT, _on_main()) + "\n"
        elif args.command == "notes":
            changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
            out = release_notes(changelog, args.version) + "\n"
        else:
            out = sha256sums(args.files)
    except (ValueError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
