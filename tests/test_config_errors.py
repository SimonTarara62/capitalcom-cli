"""Missing credentials must surface as CONFIG_MISSING (exit 3), not a traceback."""

import json
import subprocess
import sys


def _run(*args, env_overrides):
    import os

    env = {**os.environ, "CAP_ENV_FILE": "/nonexistent-capctl.env", **env_overrides}
    # ensure no ambient creds leak in from the developer's shell
    for k in ("CAP_API_KEY", "CAP_IDENTIFIER", "CAP_API_PASSWORD"):
        env.pop(k, None)
    return subprocess.run(
        [sys.executable, "-m", "capital_cli", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_missing_creds_exit_3_and_no_traceback():
    proc = _run("account", "list", env_overrides={})
    assert proc.returncode == 3, proc.stderr
    assert "Traceback" not in proc.stderr


def test_missing_creds_json_is_parseable():
    proc = _run("--json", "account", "list", env_overrides={})
    assert proc.returncode == 3
    payload = json.loads(proc.stderr.strip().splitlines()[-1])
    assert payload["ok"] is False
    assert payload["error"]["code"] == "CONFIG_MISSING"


# ----- CAP_PREVIEW_REUSE -----


def _fresh_config(monkeypatch, value=None):
    from capital_cli.core.config import get_config, reset_config

    if value is not None:
        monkeypatch.setenv("CAP_PREVIEW_REUSE", value)
    reset_config()
    return get_config()


def test_preview_reuse_defaults_to_block(monkeypatch):
    from capital_cli.core.config import PreviewReuse

    cfg = _fresh_config(monkeypatch)
    assert cfg.cap_preview_reuse is PreviewReuse.BLOCK
    assert cfg.preview_single_use is True


def test_preview_reuse_allow_disables_single_use(monkeypatch):
    from capital_cli.core.config import PreviewReuse

    cfg = _fresh_config(monkeypatch, "allow")
    assert cfg.cap_preview_reuse is PreviewReuse.ALLOW
    assert cfg.preview_single_use is False


def test_preview_reuse_ask_is_single_use(monkeypatch):
    from capital_cli.core.config import PreviewReuse

    cfg = _fresh_config(monkeypatch, "ask")
    assert cfg.cap_preview_reuse is PreviewReuse.ASK
    assert cfg.preview_single_use is True


def test_preview_reuse_is_case_and_whitespace_insensitive(monkeypatch):
    from capital_cli.core.config import PreviewReuse

    assert _fresh_config(monkeypatch, "BLOCK").cap_preview_reuse is PreviewReuse.BLOCK
    assert _fresh_config(monkeypatch, " allow ").cap_preview_reuse is PreviewReuse.ALLOW


def test_preview_reuse_unknown_value_is_config_invalid(monkeypatch):
    import pytest

    from capital_cli.core.errors import ConfigError, ConfigMissingError, ErrorCode

    with pytest.raises(ConfigError) as exc:
        _fresh_config(monkeypatch, "sometimes")
    assert not isinstance(exc.value, ConfigMissingError)
    assert exc.value.code == ErrorCode.CONFIG_INVALID


def test_preview_reuse_error_names_the_variable(monkeypatch):
    import pytest

    from capital_cli.core.errors import ConfigError

    with pytest.raises(ConfigError) as exc:
        _fresh_config(monkeypatch, "sometimes")
    assert "CAP_PREVIEW_REUSE" in str(exc.value)
    assert "block, allow, ask" in str(exc.value)
