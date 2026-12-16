"""Offline guards on the Homebrew bump workflow: triggers, rights, the tap token, the tag check.

The workflow cannot run before a release exists, so the resolve step's shell body is run here
against a stub ``curl`` (bash only, so skipped on Windows).
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

from tests._workflows import load, text

NAME = "homebrew-bump.yml"
WF = load(NAME)
JOB = WF["jobs"]["bump"]
STEPS = {step["name"]: step for step in JOB["steps"]}
RESOLVE = STEPS["Resolve the sdist on PyPI"]
OPEN_PR = STEPS["Open the bump pull request in the tap"]


def test_triggers_are_the_release_call_and_a_manual_run():
    assert set(WF["on"]) == {"workflow_call", "workflow_dispatch"}
    for trigger in ("workflow_call", "workflow_dispatch"):
        tag = WF["on"][trigger]["inputs"]["tag"]
        assert tag["required"] is True, trigger
    assert WF["on"]["workflow_call"]["inputs"]["tag"]["type"] == "string"
    secrets = WF["on"]["workflow_call"]["secrets"]
    assert set(secrets) == {"HOMEBREW_TAP_TOKEN"}
    assert secrets["HOMEBREW_TAP_TOKEN"]["required"] is True


def test_the_tag_comes_from_the_input_only():
    assert JOB["env"]["TAG"] == "${{ inputs.tag }}"
    assert "github.ref_name" not in text(NAME)


def test_job_rights_and_timeout():
    assert WF["permissions"] == {"contents": "read"}
    # bash, as in the tests below: GitHub then runs every step with pipefail.
    assert WF["defaults"] == {"run": {"shell": "bash"}}
    assert JOB["permissions"] == {}
    assert JOB["timeout-minutes"] == 30


def test_the_tap_token_is_only_in_the_step_that_opens_the_pull_request():
    holders = [name for name, step in STEPS.items() if "HOMEBREW_TAP_TOKEN" in json.dumps(step)]
    assert holders == [OPEN_PR["name"]]
    assert OPEN_PR["env"]["GH_TOKEN"] == "${{ secrets.HOMEBREW_TAP_TOKEN }}"
    assert "env" not in JOB or "HOMEBREW_TAP_TOKEN" not in json.dumps(JOB["env"])


def test_header_says_who_calls_it():
    header = " ".join(text(NAME).split("jobs:")[0].replace("# ", "").split())
    assert "release workflow calls this last, after the published files are verified" in header
    assert "manual run repeats a bump for a published version" in header


# --- the resolve step, run against a stub curl ---------------------------------------------

STUB_CURL = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB/calls"
cat "$STUB/pypi.json"
"""

PYPI_JSON = {
    "urls": [
        {
            "packagetype": "bdist_wheel",
            "url": "https://files.example/wheel.whl",
            "digests": {"sha256": "1" * 64},
        },
        {
            "packagetype": "sdist",
            "url": "https://files.example/capitalcom_cli-0.8.1.tar.gz",
            "digests": {"sha256": "2" * 64},
        },
    ]
}

windows = pytest.mark.skipif(sys.platform == "win32", reason="runs the bash step")


def _run_resolve(tmp_path, tag):
    stub, bin_dir = tmp_path / "stub", tmp_path / "bin"
    stub.mkdir()
    bin_dir.mkdir()
    (stub / "calls").write_text("", encoding="utf-8")
    (stub / "pypi.json").write_text(json.dumps(PYPI_JSON), encoding="utf-8")
    curl = bin_dir / "curl"
    curl.write_text(STUB_CURL, encoding="utf-8")
    curl.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(RESOLVE["run"], encoding="utf-8")
    output = tmp_path / "output"
    output.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB": str(stub),
        "TAG": tag,
        "PACKAGE": "capitalcom-cli",
        "GITHUB_OUTPUT": str(output),
    }
    # GitHub runs a bash step as: bash --noprofile --norc -eo pipefail <file>
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    calls = (stub / "calls").read_text(encoding="utf-8").splitlines()
    return result, calls, output.read_text(encoding="utf-8")


@windows
@pytest.mark.parametrize("tag", ["v0.9.0rc1", "v0.9", "main", "", "v0.9.0; echo x"])
def test_resolve_refuses_anything_but_a_final_tag(tmp_path, tag):
    result, calls, output = _run_resolve(tmp_path, tag)
    assert result.returncode != 0
    assert "not a final release tag" in result.stdout
    assert f"'{tag}'" in result.stdout
    assert calls == []
    assert output == ""


@windows
@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
@pytest.mark.parametrize("tag", ["v0.8.1", "refs/tags/v0.8.1", "0.8.1"])
def test_resolve_takes_url_and_hash_of_the_sdist_from_pypi(tmp_path, tag):
    result, calls, output = _run_resolve(tmp_path, tag)
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.splitlines() == [
        "version=0.8.1",
        "url=https://files.example/capitalcom_cli-0.8.1.tar.gz",
        f"sha256={'2' * 64}",
    ]
    assert calls == ["-fsS https://pypi.org/pypi/capitalcom-cli/0.8.1/json"]
