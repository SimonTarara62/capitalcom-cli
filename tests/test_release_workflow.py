"""Offline guards on the release workflow (release.yml): trigger, job order, rights, commands.

The workflow cannot run before a tag is pushed, so these checks are its only test here. The
draft-release and publish-release steps guard an irreversible path, so their shell bodies are
also run against a stub ``gh`` (see the end of this file).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests._workflows import load, run_text, write_scopes

WF = load("release.yml")
JOBS = WF["jobs"]
REPO_WORKFLOW = "/.github/workflows/release.yml"


def _uses(job: dict, action: str) -> list[dict]:
    return [s for s in job.get("steps", []) if s.get("uses", "").startswith(f"{action}@")]


def test_release_triggers_only_on_version_tags():
    assert WF["name"] == "Release"
    assert WF["on"] == {
        "push": {"tags": ["v[0-9]+.[0-9]+.[0-9]+", "v[0-9]+.[0-9]+.[0-9]+rc[0-9]+"]}
    }
    assert WF["permissions"] == {"contents": "read"}
    assert WF["concurrency"]["cancel-in-progress"] is False
    assert "github.ref" in WF["concurrency"]["group"]


def test_job_order():
    needs = {job_id: job.get("needs", []) for job_id, job in JOBS.items()}
    needs = {job_id: {n} if isinstance(n, str) else set(n) for job_id, n in needs.items()}
    assert needs == {
        "build": set(),
        "attest": {"build"},
        "draft-release": {"build", "attest"},
        "publish-pypi": {"build", "draft-release"},
        "publish-release": {"build", "publish-pypi"},
        "verify": {"publish-release"},
        "homebrew": {"build", "verify"},
    }


def test_only_the_homebrew_job_has_a_condition():
    assert [job_id for job_id, job in JOBS.items() if "if" in job] == ["homebrew"]


def test_job_environments():
    common = {
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "TAG": "${{ github.ref_name }}",
    }
    kind = {"KIND": "${{ needs.build.outputs.kind }}"}
    assert {job_id: job.get("env") for job_id, job in JOBS.items() if "env" in job} == {
        "draft-release": {**common, **kind},
        "publish-release": {**common, **kind},
        "verify": {**common, "REPO": "${{ github.repository }}"},
    }


def test_every_download_names_its_artifact_and_path():
    downloads = {
        job_id: [
            (s["with"]["name"], s["with"]["path"]) for s in _uses(job, "actions/download-artifact")
        ]
        for job_id, job in JOBS.items()
    }
    assert downloads == {
        "build": [],
        "attest": [("dist", "files"), ("release-files", "files")],
        "draft-release": [
            ("dist", "files"),
            ("release-files", "files"),
            ("attestations", "files"),
            ("release-meta", "meta"),
        ],
        "publish-pypi": [("dist", "dist")],
        "publish-release": [],
        "verify": [],
        "homebrew": [],
    }


def test_token_rights_per_job():
    rights = {job_id: job.get("permissions") for job_id, job in JOBS.items()}
    assert rights == {
        "build": None,
        "attest": {"id-token": "write", "attestations": "write", "artifact-metadata": "write"},
        "draft-release": {"contents": "write"},
        "publish-pypi": {"id-token": "write"},
        "publish-release": {"contents": "write"},
        "verify": {"contents": "read", "attestations": "read"},
        "homebrew": None,
    }


def test_token_holding_jobs_run_no_repository_code():
    holders = {job_id for job_id, job in JOBS.items() if write_scopes(job)}
    assert holders == {"attest", "draft-release", "publish-pypi", "publish-release"}
    for job_id in holders:
        job = JOBS[job_id]
        assert not _uses(job, "actions/checkout"), job_id
        run = run_text(job)
        for command in ("pip ", "uv ", "npx", "npm ", "curl"):
            assert command not in run, (job_id, command)


def test_pypi_job_keeps_the_trusted_publisher_identity():
    job = JOBS["publish-pypi"]
    assert job["environment"]["name"] == "pypi"
    assert job["environment"]["url"] == "https://pypi.org/p/capitalcom-cli"
    publish = _uses(job, "pypa/gh-action-pypi-publish")
    assert len(publish) == 1
    # The action's defaults: upload dist/, with PyPI attestations.
    assert "with" not in publish[0]
    download = _uses(job, "actions/download-artifact")
    assert [(s["with"]["name"], s["with"]["path"]) for s in download] == [("dist", "dist")]
    # The trusted publisher is registered for release.yml: the job stays in this file.
    assert "uses" not in job


def test_release_is_drafted_before_pypi_and_published_after():
    draft = run_text(JOBS["draft-release"])
    assert "--draft" in draft and "--verify-tag" in draft
    assert "--prerelease" in draft
    for job_id, job in JOBS.items():
        assert ("--draft=false" in run_text(job)) == (job_id == "publish-release"), job_id
    publish = run_text(JOBS["publish-release"])
    assert 'gh release edit "$TAG" --draft=false' in publish
    assert "--latest" in publish and "--latest=false" in publish


def test_draft_release_is_idempotent_and_refuses_a_published_release():
    run = run_text(JOBS["draft-release"])
    assert "--json isDraft" in run
    assert "--json assets" in run
    assert "--pattern SHA256SUMS" in run and "cmp -s" in run
    assert "release not found" in run
    # --clobber only on the incomplete-draft path; ::error:: on the published path and on
    # the different-files path (and on an unexpected gh error).
    incomplete = run.index("incomplete draft")
    create = run.index("gh release create")
    assert all(incomplete < i < create for i in _positions(run, "--clobber"))
    assert len(_positions(run, "--clobber")) == 2
    assert run.count("::error::") == 4


def _positions(text: str, needle: str) -> list[int]:
    found, start = [], 0
    while (i := text.find(needle, start)) != -1:
        found.append(i)
        start = i + 1
    return found


def test_attest_covers_every_release_file():
    job = JOBS["attest"]
    names = [s["with"]["name"] for s in _uses(job, "actions/download-artifact")]
    assert names == ["dist", "release-files"]
    attest = _uses(job, "actions/attest")
    assert len(attest) == 1
    assert attest[0]["with"] == {"subject-checksums": "files/SHA256SUMS"}
    run = run_text(job)
    assert "sha256sum --check SHA256SUMS" in run
    assert "provenance.sigstore.json" in run
    assert "sbom" not in json.dumps(job)
    upload = _uses(job, "actions/upload-artifact")
    assert len(upload) == 1 and upload[0]["with"]["name"] == "attestations"
    assert upload[0]["with"]["path"].split() == ["attestations/provenance.sigstore.json"]
    # The draft release carries the signature bundle.
    draft = [s["with"]["name"] for s in _uses(JOBS["draft-release"], "actions/download-artifact")]
    assert set(draft) == {"dist", "release-files", "release-meta", "attestations"}


def test_verify_job_is_read_only_and_runs_the_documented_commands():
    job = JOBS["verify"]
    assert write_scopes(job) == {}
    assert "if" not in job
    setup = _uses(job, "actions/setup-python")
    assert len(setup) == 1 and setup[0]["with"]["python-version"] == "3.12"
    run = run_text(job)
    for command in (
        "python -m pip install --require-hashes -r ci/requirements-verify.txt",
        'gh release download "$TAG"',
        "sha256sum --check SHA256SUMS",
        "done < SHA256SUMS",
        "gh attestation verify",
        f'--signer-workflow "$REPO{REPO_WORKFLOW}"',
        '--source-ref "refs/tags/$TAG"',
        'gh release verify "$TAG"',
        'gh release verify-asset "$TAG" ./*.whl',
        'gh release verify-asset "$TAG" ./*.tar.gz',
        "for file in ./*.whl ./*.tar.gz; do",
        'pypi-attestations verify pypi --repository "https://github.com/$REPO"',
        "$(seq 1 10)",
    ):
        assert command in run, command
    for absent in ("uv ", "export PATH", "--predicate-type", "mcpb"):
        assert absent not in run, absent


def test_verify_checks_the_sums_of_the_downloaded_release_first():
    steps = [s for s in JOBS["verify"]["steps"] if "run" in s]
    download = next(i for i, s in enumerate(steps) if "gh release download" in s["run"])
    assert steps[download]["run"] == 'gh release download "$TAG" --dir "$RUNNER_TEMP/release"'
    checks = steps[download + 1 :]
    assert checks[0]["name"] == "Checksums"
    assert checks[0]["run"].strip() == "sha256sum --check SHA256SUMS"
    assert [s["working-directory"] for s in checks] == ["${{ runner.temp }}/release"] * 4


def test_release_build_passes_only_the_tag():
    job = JOBS["build"]
    assert job["uses"] == "$/.github/workflows/build.yml"
    assert job["with"] == {"release_tag": "${{ github.ref_name }}"}


def test_homebrew_runs_last_for_final_versions_only():
    job = JOBS["homebrew"]
    assert set(job["needs"]) == {"build", "verify"}
    assert job["if"] == "needs.build.outputs.kind == 'final'"
    assert job["uses"] == "$/.github/workflows/homebrew-bump.yml"
    assert job["with"] == {"tag": "${{ github.ref_name }}"}
    assert job["secrets"] == {"HOMEBREW_TAP_TOKEN": "${{ secrets.HOMEBREW_TAP_TOKEN }}"}
    # The called workflow asks for contents: read; a caller that grants less fails at startup.
    assert "permissions" not in job


def test_called_workflows_ask_for_no_more_than_the_caller_grants():
    granted = {"contents": "read"}
    called = [job for job in JOBS.values() if job.get("uses", "").startswith("$/")]
    assert len(called) == 2
    for job in called:
        name = job["uses"].rsplit("/", 1)[1]
        assert job.get("permissions", WF["permissions"]) == granted, name
        asked = [("workflow", load(name)["permissions"])] + [
            (job_id, inner.get("permissions", {})) for job_id, inner in load(name)["jobs"].items()
        ]
        for where, permissions in asked:
            assert isinstance(permissions, dict), (name, where)
            assert permissions.items() <= granted.items(), (name, where, permissions)


def test_no_other_job_sees_a_secret():
    for job_id, job in JOBS.items():
        assert ("secrets." in json.dumps(job)) == (job_id == "homebrew"), job_id


# --- the draft-release and publish-release steps, run against a stub gh ----------------------

DRAFT_STEP = "Create the draft, or refresh an existing draft"
PUBLISH_STEP = "Publish the draft"
TAG = "v1.2.3"
SUMS = "aa  capitalcom_cli-1.2.3-py3-none-any.whl\nbb  capitalcom_cli-1.2.3.tar.gz\n"
OTHER_FILES = (
    "capitalcom_cli-1.2.3-py3-none-any.whl",
    "capitalcom_cli-1.2.3.tar.gz",
    "provenance.sigstore.json",
)

# Answers from the scenario in $STUB/: state (none | draft | published | error), assets (the
# names listed on the release), draft-sums (the draft's SHA256SUMS), download-fails (present:
# the download fails). Every call is logged, one line per call, in $STUB/calls.
STUB_GH = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB/calls"
case "$1 $2" in
  "release view")
    case "$*" in
      *isDraft*)
        case "$(cat "$STUB/state")" in
          none) echo "release not found" >&2; exit 1 ;;
          error) echo "HTTP 502: Bad Gateway" >&2; exit 1 ;;
          draft) echo true ;;
          published) echo false ;;
        esac ;;
      *assets*) cat "$STUB/assets" ;;
      *) echo "stub: unexpected view: $*" >&2; exit 2 ;;
    esac ;;
  "release download")
    [ -e "$STUB/download-fails" ] && { echo "HTTP 500" >&2; exit 1; }
    dir=""
    while [ $# -gt 0 ]; do
      if [ "$1" = --dir ]; then dir="$2"; fi
      shift
    done
    cp "$STUB/draft-sums" "${dir:-.}/SHA256SUMS" ;;
  "release create" | "release upload" | "release edit") ;;
  *) echo "stub: unexpected call: $*" >&2; exit 2 ;;
esac
"""


def _step_body(job_id: str, name: str) -> str:
    steps = [s for s in JOBS[job_id]["steps"] if s.get("name") == name]
    assert len(steps) == 1
    return steps[0]["run"]


def _run_step(tmp_path: Path, body: str, state: str = "none", kind: str = "final",
              assets: str = "", draft_sums: str = SUMS, download_fails: bool = False):  # fmt: skip
    work, stub, bin_dir, temp = (tmp_path / d for d in ("work", "stub", "bin", "temp"))
    for d in (work / "files", work / "meta", stub, bin_dir, temp):
        d.mkdir(parents=True)
    # The job's layout: dist, release-files and attestations in files/, release-meta in meta/.
    for name in OTHER_FILES:
        (work / "files" / name).write_text(name, encoding="utf-8")
    (work / "files" / "SHA256SUMS").write_text(SUMS, encoding="utf-8")
    (work / "meta" / "release-notes.md").write_text("notes", encoding="utf-8")
    (stub / "state").write_text(state, encoding="utf-8")
    (stub / "assets").write_text(assets, encoding="utf-8")
    (stub / "draft-sums").write_text(draft_sums, encoding="utf-8")
    (stub / "calls").write_text("", encoding="utf-8")
    if download_fails:
        (stub / "download-fails").write_text("", encoding="utf-8")
    gh = bin_dir / "gh"
    gh.write_text(STUB_GH, encoding="utf-8")
    gh.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(body, encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB": str(stub),
        "RUNNER_TEMP": str(temp),
        "TAG": TAG,
        "KIND": kind,
        "GH_TOKEN": "stub-token",
        "GH_REPO": "owner/repo",
    }
    # GitHub runs a bash step as: bash --noprofile --norc -eo pipefail <file>
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=work, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    calls = (stub / "calls").read_text(encoding="utf-8").splitlines()
    return result, calls


def _run_draft(tmp_path: Path, state: str, **scenario):
    return _run_step(tmp_path, _step_body("draft-release", DRAFT_STEP), state, **scenario)


def _writes(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith(("release create", "release upload"))]


windows = pytest.mark.skipif(sys.platform == "win32", reason="runs the bash step")


@windows
def test_draft_step_creates_a_final_draft_and_uploads_the_sums_last(tmp_path):
    result, calls = _run_draft(tmp_path, "none")
    assert result.returncode == 0, result.stdout + result.stderr
    writes = _writes(calls)
    assert len(writes) == 2
    create, last = writes
    assert create.startswith(f"release create {TAG} --draft --verify-tag")
    assert "--prerelease" not in create
    assert "SHA256SUMS" not in create
    for name in OTHER_FILES:
        assert f"files/{name}" in create, name
    assert last.startswith(f"release upload {TAG} files/SHA256SUMS")


@windows
def test_draft_step_marks_a_candidate_as_prerelease(tmp_path):
    result, calls = _run_draft(tmp_path, "none", kind="candidate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--prerelease" in _writes(calls)[0]


@windows
def test_draft_step_leaves_a_complete_draft_with_the_same_files(tmp_path):
    result, calls = _run_draft(tmp_path, "draft", assets="x.whl\nSHA256SUMS\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _writes(calls) == []
    assert any(c.startswith(f"release download {TAG} --pattern SHA256SUMS") for c in calls)


@windows
def test_draft_step_refuses_a_complete_draft_with_different_files(tmp_path):
    result, calls = _run_draft(
        tmp_path, "draft", assets="SHA256SUMS\n", draft_sums=SUMS.replace("aa", "cc")
    )
    assert result.returncode != 0
    assert "::error::" in result.stdout
    # The message is true after "Re-run all jobs", before or after PyPI, and gives no advice
    # that the run cannot follow: it points to the Recovery section.
    assert "differ from the files already in the draft" in result.stdout
    assert '"Re-run all jobs"' in result.stdout
    assert "The draft was not changed" in result.stdout
    assert "cannot finish" not in result.stdout
    assert "Recovery" in result.stdout and "RELEASING.md" in result.stdout
    assert "Re-run failed jobs" not in result.stdout
    assert _writes(calls) == []


@windows
def test_draft_step_fails_when_a_listed_sums_file_cannot_be_downloaded(tmp_path):
    result, calls = _run_draft(tmp_path, "draft", assets="SHA256SUMS\n", download_fails=True)
    assert result.returncode != 0
    assert _writes(calls) == []


@windows
def test_draft_step_completes_an_incomplete_draft_sums_last(tmp_path):
    result, calls = _run_draft(tmp_path, "draft", assets="x.whl\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(c.startswith("release download") for c in calls)
    writes = _writes(calls)
    assert len(writes) == 2
    others, last = writes
    assert others.startswith(f"release upload {TAG} ") and "--clobber" in others
    assert "SHA256SUMS" not in others
    for name in OTHER_FILES:
        assert f"files/{name}" in others, name
    assert last.startswith(f"release upload {TAG} files/SHA256SUMS")


@windows
def test_draft_step_refuses_a_published_release(tmp_path):
    result, calls = _run_draft(tmp_path, "published")
    assert result.returncode != 0
    assert "::error::" in result.stdout
    assert _writes(calls) == []


@windows
def test_draft_step_fails_on_an_unexpected_gh_error(tmp_path):
    result, calls = _run_draft(tmp_path, "error")
    assert result.returncode != 0
    assert _writes(calls) == []


@windows
@pytest.mark.parametrize("kind", ["", "rc"])
@pytest.mark.parametrize(
    ("job_id", "name"), [("draft-release", DRAFT_STEP), ("publish-release", PUBLISH_STEP)]
)
def test_an_unknown_kind_stops_the_step_before_any_gh_call(tmp_path, job_id, name, kind):
    result, calls = _run_step(tmp_path, _step_body(job_id, name), kind=kind)
    assert result.returncode == 1
    assert f"::error::unknown release kind '{kind}'" in result.stdout
    assert calls == []


@windows
@pytest.mark.parametrize(
    ("kind", "latest"), [("final", "--latest"), ("candidate", "--latest=false")]
)
def test_publish_step_marks_a_candidate_as_not_latest(tmp_path, kind, latest):
    body = _step_body("publish-release", PUBLISH_STEP)
    result, calls = _run_step(tmp_path, body, kind=kind)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"release edit {TAG} --draft=false {latest}"]
