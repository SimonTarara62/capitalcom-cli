"""Offline guards on the GitHub workflows: pins, permissions, the pinned build, the CI gate."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests._workflows import all_names, load, run_text, text, uses_lines, write_scopes

ROOT = Path(__file__).resolve().parents[1]
CI_DIR = ROOT / "ci"

# Workflows that run only shell steps and use no action.
NO_USES = {"homebrew-bump.yml"}
CHECKED = all_names()
# The one workflow whose jobs hold write or identity rights (tests/test_release_workflow.py).
RELEASE = "release.yml"

PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}\s+#\s*v\d+(\.\d+){0,2}\S*$")
LOCAL_WORKFLOW = re.compile(r"^\$/\.github/workflows/[\w.-]+\.yml$")
# The two jobs that install the newest releases the open version ranges allow, on purpose.
UNPINNED_INSTALL_JOBS = {("ci.yml", "test"), ("ci.yml", "smoke")}
# Installers that fetch code without a hash pin.
UNPINNED_TOOL = re.compile(r"(?<![\w./-])(npm|npx|pipx|uvx|uv)(?=\s|$)")


def _steps(name: str) -> list[tuple[str, dict]]:
    return [
        (job_id, step)
        for job_id, job in load(name)["jobs"].items()
        for step in job.get("steps", [])
    ]


def _commands(run: str) -> list[str]:
    """Shell lines of a run body, with backslash continuations joined."""
    return run.replace("\\\n", " ").splitlines()


# --- every workflow -------------------------------------------------------------------------


def test_the_rules_cover_every_workflow():
    assert {"ci.yml", "build.yml", "homebrew-bump.yml", RELEASE} <= set(CHECKED)


def test_every_checked_workflow_declares_read_only_workflow_permissions():
    for name in CHECKED:
        assert load(name)["permissions"] == {"contents": "read"}, name


def test_every_action_is_pinned_to_a_commit_with_a_version_comment():
    for name in CHECKED:
        lines = uses_lines(name)
        assert lines or name in NO_USES, name
        for line in lines:
            assert LOCAL_WORKFLOW.match(line) or PINNED.match(line), f"{name}: {line}"


def test_only_allowed_action_owners():
    allowed = {"actions", "github", "pypa", "zizmorcore"}
    for name in CHECKED:
        for line in uses_lines(name):
            if not LOCAL_WORKFLOW.match(line):
                assert line.split("/", 1)[0] in allowed, f"{name}: {line}"


def test_checkout_never_persists_credentials():
    seen = 0
    for name in CHECKED:
        for job_id, step in _steps(name):
            if step.get("uses", "").startswith("actions/checkout@"):
                seen += 1
                assert step.get("with", {}).get("persist-credentials") is False, (name, job_id)
    assert seen


def test_no_floating_downloads():
    for name in CHECKED:
        body = text(name)
        assert "npx -y" not in body, name
        assert "pip install --upgrade" not in body, name
        assert "/releases/latest/" not in body, name
        assert not re.search(r"curl[^\n|]*\|\s*(tar|sh|bash)\b", body), name


def test_no_expression_inside_a_run_body():
    for name in CHECKED:
        for job_id, step in _steps(name):
            assert "${{" not in step.get("run", ""), f"{name} {job_id}: pass it through env"


def test_no_dependency_cache():
    for name in CHECKED:
        for job_id, step in _steps(name):
            uses = step.get("uses", "")
            assert "actions/cache" not in uses, (name, job_id)
            if uses.startswith("actions/setup-python@"):
                assert "cache" not in step.get("with", {}), (name, job_id)


def test_every_job_has_a_timeout():
    for name in CHECKED:
        for job_id, job in load(name)["jobs"].items():
            if "uses" not in job:  # a job that calls a reusable workflow cannot set one
                assert isinstance(job.get("timeout-minutes"), int), (name, job_id)


def test_no_job_outside_the_release_workflow_holds_a_write_scope():
    for name in CHECKED:
        if name == RELEASE:
            continue
        for job_id, job in load(name)["jobs"].items():
            assert write_scopes(job) == {}, (name, job_id)


def test_pip_installs_require_hashes_outside_the_two_jobs_that_test_open_ranges():
    seen = set()
    for name in CHECKED:
        for job_id, job in load(name)["jobs"].items():
            for line in _commands(run_text(job)):
                if "pip install" not in line:
                    continue
                seen.add((name, job_id))
                if (name, job_id) not in UNPINNED_INSTALL_JOBS:
                    assert "--require-hashes" in line, f"{name} {job_id}: {line}"
    assert UNPINNED_INSTALL_JOBS <= seen


def _release_run_workflows() -> list[str]:
    """release.yml and every workflow it calls."""
    called = [job["uses"] for job in load(RELEASE)["jobs"].values() if "uses" in job]
    return [RELEASE] + sorted(uses.rsplit("/", 1)[1] for uses in called)


def test_a_release_run_installs_nothing_unpinned():
    # Jobs of one run share their artifacts: an unpinned install in any job of a release run
    # could overwrite the files that are released.
    names = _release_run_workflows()
    assert names == [RELEASE, "build.yml", "homebrew-bump.yml"]
    for name in names:
        for job_id, job in load(name)["jobs"].items():
            for line in _commands(run_text(job)):
                if "pip install" in line:
                    assert "--require-hashes" in line, f"{name} {job_id}: {line}"
                assert not UNPINNED_TOOL.search(line), f"{name} {job_id}: {line}"


def test_no_workflow_continues_on_error():
    for name in CHECKED:
        assert "continue-on-error" not in text(name), name


def test_jobs_with_unpinned_installs_cannot_reach_a_release():
    for name, job_id in sorted(UNPINNED_INSTALL_JOBS):
        job = load(name)["jobs"][job_id]
        assert write_scopes(job) == {}, (name, job_id)
        assert "secrets." not in json.dumps(job), (name, job_id)
        for step in job["steps"]:
            assert not step.get("uses", "").startswith("actions/upload-artifact@"), (name, job_id)


# --- ci.yml ---------------------------------------------------------------------------------

CI_JOBS = load("ci.yml")["jobs"]
REQUIRED = {"test", "zizmor", "build", "smoke"}


def test_ci_jobs():
    assert set(CI_JOBS) == {"test", "zizmor", "dependency-review", "build", "smoke", "required"}


def test_ci_triggers():
    assert load("ci.yml")["on"] == {
        "push": {"branches": ["main"]},
        "pull_request": {"branches": ["main"]},
    }


def test_the_required_checks_always_run():
    for job_id in sorted(REQUIRED):
        assert "if" not in CI_JOBS[job_id], job_id


def test_matrix_matches_classifiers():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    classifiers = re.findall(r'"Programming Language :: Python :: (3\.\d+)"', pyproject)
    matrix = CI_JOBS["test"]["strategy"]["matrix"]
    assert matrix["python-version"] == classifiers == ["3.10", "3.11", "3.12"]
    assert matrix["os"] == ["ubuntu-latest", "windows-latest"]


def test_test_job_keeps_its_steps_and_does_not_upgrade_pip():
    job = CI_JOBS["test"]
    assert job["timeout-minutes"] == 20
    assert job["strategy"]["fail-fast"] is False
    run = run_text(job)
    for command in (
        'python -m pip install -e ".[dev]"',
        "python -m ruff check capital_cli tests",
        "python -m mypy capital_cli",
        "python -m pytest -q",
        "git diff --exit-code docs/CLI.md",
    ):
        assert command in run, command
    assert "--upgrade" not in run
    names = ("Lint", "Type", "Test")
    checks = {s["name"]: s["run"] for s in job["steps"] if s.get("name", "").startswith(names)}
    assert checks == {
        "Lint (ruff)": "python -m ruff check capital_cli tests",
        "Type-check (mypy)": "python -m mypy capital_cli",
        "Test (offline suite)": "python -m pytest -q",
    }


def test_required_job_gates_on_every_check():
    job = CI_JOBS["required"]
    assert job["name"] == "required checks"
    assert set(job["needs"]) == REQUIRED
    assert job["if"] == "always()"
    assert "toJSON(needs)" in str(job["steps"])
    # bash, as in the tests below: GitHub then runs the step with pipefail.
    assert [s.get("shell") for s in job["steps"]] == ["bash"]
    assert 'expected = {"test", "zizmor", "build", "smoke"}' in _gate_body()


def _gate_body() -> str:
    steps = [s for s in CI_JOBS["required"]["steps"] if "run" in s]
    assert len(steps) == 1
    return steps[0]["run"]


def _run_gate(tmp_path, results: dict[str, str]):
    script = tmp_path / "gate.sh"
    script.write_text(_gate_body(), encoding="utf-8")
    needs = {job: {"result": result, "outputs": {}} for job, result in results.items()}
    # GitHub runs a bash step as: bash --noprofile --norc -eo pipefail <file>
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={**os.environ, "NEEDS": json.dumps(needs)},
        capture_output=True,
        text=True,
        check=False,
    )


ALL_GREEN = dict.fromkeys(sorted(REQUIRED), "success")


@pytest.mark.skipif(sys.platform == "win32", reason="runs the bash step")
def test_required_gate_passes_when_every_check_succeeded(tmp_path):
    result = _run_gate(tmp_path, ALL_GREEN)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="runs the bash step")
@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped"])
@pytest.mark.parametrize("job", sorted(REQUIRED))
def test_required_gate_fails_when_one_check_did_not_succeed(tmp_path, job, outcome):
    result = _run_gate(tmp_path, {**ALL_GREEN, job: outcome})
    assert result.returncode != 0
    assert "not every required check succeeded" in result.stdout + result.stderr
    assert job in result.stdout + result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="runs the bash step")
@pytest.mark.parametrize("job", sorted(REQUIRED))
def test_required_gate_fails_when_a_check_is_missing(tmp_path, job):
    result = _run_gate(tmp_path, {k: v for k, v in ALL_GREEN.items() if k != job})
    assert result.returncode != 0
    assert job in result.stdout + result.stderr


def test_zizmor_runs_without_a_write_scope():
    action = [
        s
        for s in CI_JOBS["zizmor"]["steps"]
        if s.get("uses", "").startswith("zizmorcore/zizmor-action@")
    ]
    assert len(action) == 1
    assert action[0]["with"]["advanced-security"] is False
    assert write_scopes(CI_JOBS["zizmor"]) == {}


def test_dependency_review_runs_on_pull_requests_and_fails_on_moderate():
    job = CI_JOBS["dependency-review"]
    assert job["name"] == "dependency review"
    assert job["if"] == "github.event_name == 'pull_request'"
    assert job["permissions"] == {"contents": "read"}
    review = [
        s for s in job["steps"] if s.get("uses", "").startswith("actions/dependency-review-action@")
    ]
    assert len(review) == 1
    assert review[0]["with"]["fail-on-severity"] == "moderate"


def test_build_is_the_shared_reusable_workflow():
    job = CI_JOBS["build"]
    # GitHub's self-repository form of ./.github/workflows/build.yml (zizmor: self-repository)
    assert job["uses"] == "$/.github/workflows/build.yml"
    assert job["permissions"] == {"contents": "read"}


# --- build.yml ------------------------------------------------------------------------------


def _build() -> dict:
    return load("build.yml")


def test_build_workflow_interface():
    call = _build()["on"]["workflow_call"]
    assert set(_build()["on"]) == {"workflow_call"}
    assert set(call["inputs"]) == {"release_tag"}
    tag = call["inputs"]["release_tag"]
    assert (tag["type"], tag["default"], tag["required"]) == ("string", "", False)
    assert call["outputs"] == {
        "kind": {
            "description": "final or candidate when a tag is given; empty otherwise",
            "value": "${{ jobs.dist.outputs.kind }}",
        }
    }
    assert set(_build()["jobs"]) == {"dist"}


def _step_with(job: dict, command: str) -> dict:
    found = [s for s in job["steps"] if command in s.get("run", "")]
    assert len(found) == 1, command
    return found[0]


def test_dist_job_builds_with_the_pinned_tools():
    job = _build()["jobs"]["dist"]
    assert job["name"] == "distribution"
    assert job["timeout-minutes"] == 15
    run = run_text(job)
    for command in (
        "python -m pip install --require-hashes -r ci/requirements-build.txt",
        "python tools/release_tools.py check-tag",
        "python -m build --no-isolation",
        "python -m twine check --strict dist/*",
        "python tools/release_tools.py sums",
        "python tools/release_tools.py notes",
    ):
        assert command in run, command
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == "${{ inputs.release_tag == '' && 1 || 0 }}"

    uploads = {
        s["with"]["name"]: s
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    }
    assert set(uploads) == {"dist", "release-files", "release-meta"}
    assert uploads["dist"]["with"]["path"].split() == ["dist/*.whl", "dist/*.tar.gz"]
    assert uploads["release-files"]["with"]["path"] == "release/SHA256SUMS"
    assert uploads["release-meta"]["with"]["path"] == "meta/release-notes.md"
    for upload in uploads.values():
        assert upload["with"]["if-no-files-found"] == "error"

    only_with_a_tag = [
        _step_with(job, "check-tag"),
        _step_with(job, "release_tools.py notes"),
        uploads["release-meta"],
    ]
    for step in only_with_a_tag:
        assert step["if"] == "inputs.release_tag != ''"
    tag = _step_with(job, "check-tag")
    assert tag["id"] == "tag"
    assert 'echo "kind=$kind" >> "$GITHUB_OUTPUT"' in _commands(tag["run"])
    installs = [i for i, s in enumerate(job["steps"]) if "pip install" in s.get("run", "")]
    assert job["steps"].index(tag) == installs[-1] + 1
    assert job["outputs"] == {"kind": "${{ steps.tag.outputs.kind }}"}
    notes = _step_with(job, "release_tools.py notes")
    assert '"${RELEASE_TAG#v}"' in notes["run"]


def test_smoke_runs_the_wheel_without_the_source_tree():
    # Only in CI, never in a release run: it installs unpinned dependencies.
    job = CI_JOBS["smoke"]
    assert job["name"] == "wheel smoke"
    assert job["needs"] == "build"
    assert job["timeout-minutes"] == 10
    assert job["strategy"]["matrix"]["python-version"] == ["3.10", "3.12"]
    uses = [s.get("uses", "") for s in job["steps"]]
    assert not any(u.startswith("actions/checkout@") for u in uses)
    download = [s for s in job["steps"] if s.get("uses", "").startswith("actions/download-")]
    assert [d["with"] for d in download] == [{"name": "dist", "path": "dist"}]
    run = run_text(job)
    assert '"$RUNNER_TEMP/venv/bin/capctl" --version' in run
    assert "from capital_cli.sdk import CapitalComApp, CapitalComConfig, RiskPolicy" in run
    assert "-m venv" in run and "pip install dist/*.whl" in run


# --- the pinned CI tools, Dependabot ---------------------------------------------------------


def _pinned_names(txt: str) -> dict[str, str]:
    """Name -> the lines of its entry, for every ``name==version`` line of a compiled file."""
    entries: dict[str, str] = {}
    current = None
    for line in txt.splitlines():
        head = re.match(r"^([A-Za-z0-9_.-]+)==", line)
        if head:
            current = head.group(1).lower().replace("_", "-")
            entries[current] = ""
        if current:
            entries[current] += line + "\n"
    return entries


@pytest.mark.parametrize("name", ["build", "verify"])
def test_ci_pins_are_complete(name):
    source = (CI_DIR / f"requirements-{name}.in").read_text(encoding="utf-8")
    compiled = (CI_DIR / f"requirements-{name}.txt").read_text(encoding="utf-8")
    assert "uv pip compile" in source
    wanted = [line.strip() for line in source.splitlines() if line.strip() and line[0] != "#"]
    assert wanted
    pins = _pinned_names(compiled)
    for package in wanted:
        assert package in pins, package
    for package, entry in pins.items():
        assert re.search(r"--hash=sha256:[0-9a-f]{64}", entry), package
    header = "\n".join(line for line in compiled.splitlines() if line.startswith("#"))
    assert "--universal --python-version=3.12 --generate-hashes" in header
    assert "/" not in header


def test_dependabot_sources():
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    updates = {(u["package-ecosystem"], u["directory"]): u for u in config["updates"]}
    assert set(updates) == {("pip", "/"), ("uv", "/ci"), ("github-actions", "/")}
    for update in updates.values():
        assert update["schedule"]["interval"] == "weekly"
        assert update["cooldown"] == {"default-days": 7}
        assert "labels" not in update
    assert updates[("pip", "/")]["versioning-strategy"] == "increase-if-necessary"
    # The root entry also reads the files in ci/; the uv entry owns them.
    assert updates[("pip", "/")]["exclude-paths"] == ["ci/**"]
    assert [g["patterns"] for g in updates[("uv", "/ci")]["groups"].values()] == [["*"]]
