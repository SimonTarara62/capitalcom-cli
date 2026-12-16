"""Keep RELEASING.md and SECURITY.md in step with the workflows they describe."""

import re

from tests._workflows import ROOT, all_names, load, run_text, uses_lines

RELEASING = ROOT / "RELEASING.md"
SECURITY = ROOT / "SECURITY.md"

VERIFY_COMMANDS = [
    "gh attestation verify",
    "--signer-workflow",
    "/.github/workflows/release.yml",
    "gh release verify",
    "gh release verify-asset",
    "pypi-attestations verify pypi",
    "sha256sum --check SHA256SUMS",
]


def _read(path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_security_names_the_commands_the_verify_job_runs():
    verify = run_text(load("release.yml")["jobs"]["verify"])
    security = _read(SECURITY)
    for command in VERIFY_COMMANDS:
        assert command in verify, f"the verify job no longer runs {command!r}"
        assert command in security, f"SECURITY.md does not name {command!r}"


def test_releasing_names_the_required_checks_and_the_environment():
    jobs = load("ci.yml")["jobs"]
    environment = load("release.yml")["jobs"]["publish-pypi"]["environment"]["name"]
    releasing = _read(RELEASING)
    for name in (jobs["required"]["name"], jobs["dependency-review"]["name"], environment):
        assert f"`{name}`" in releasing, f"RELEASING.md does not name `{name}`"


def test_releasing_lists_every_action_outside_github():
    actions = set()
    for name in all_names():
        for line in uses_lines(name):
            ref = line.split("@", 1)[0]
            if ref.startswith("$/"):
                continue
            owner = ref.split("/", 1)[0]
            if owner not in ("actions", "github"):
                actions.add(ref)
    assert actions, "expected at least one action outside GitHub"
    releasing = _read(RELEASING)
    for action in sorted(actions):
        # The exact pattern to enter in the Actions policy.
        assert f"`{action}@*`" in releasing, f"RELEASING.md does not list `{action}@*`"


def test_releasing_holds_the_compile_command():
    header = (ROOT / "ci" / "requirements-build.txt").read_text(encoding="utf-8")
    match = re.search(r"^#\s+(uv pip compile .+)$", header, re.MULTILINE)
    assert match, "no compile command in the header of ci/requirements-build.txt"
    assert match.group(1) in _read(RELEASING)


def test_the_draft_step_points_at_an_existing_recovery_section():
    assert "Recovery in RELEASING.md" in run_text(load("release.yml")["jobs"]["draft-release"])
    assert re.search(r"^## Recovery$", _read(RELEASING), re.MULTILINE)


def test_docs_stay_unofficial():
    assert "unofficial" in _read(RELEASING).lower()
