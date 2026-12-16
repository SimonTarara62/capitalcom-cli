"""Read the GitHub workflow files for the offline CI guards (tests/test_ci_workflow.py)."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def load(name: str) -> dict:
    """``yaml.safe_load`` of a workflow; YAML 1.1 reads the key ``on`` as True, so it is put back."""
    data = yaml.safe_load(text(name))
    if True in data:
        data["on"] = data.pop(True)
    return data


def all_names() -> list[str]:
    return sorted(p.name for p in WORKFLOWS.glob("*.yml"))


def uses_lines(name: str) -> list[str]:
    """The raw text after every ``uses:``, the version comment included."""
    return re.findall(r"^\s*(?:-\s*)?uses:\s*(.+?)\s*$", text(name), re.MULTILINE)


def run_text(job: dict) -> str:
    return "\n".join(step["run"] for step in job.get("steps", []) if "run" in step)


def write_scopes(job: dict) -> dict[str, str]:
    permissions = job.get("permissions") or {}
    if isinstance(permissions, str):
        return {"*": permissions} if permissions == "write-all" else {}
    return {scope: value for scope, value in permissions.items() if value == "write"}
