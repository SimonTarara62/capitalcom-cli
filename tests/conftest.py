"""Shared fixtures for CLI command tests."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from capital_cli.core import session as session_mod


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


# The mark of a saved session is a deliberately slow hash (about 30 ms). Hundreds of tests
# make one, so they use fewer rounds; test_session_owner.py checks the real number.
MARK_ROUNDS_AS_SHIPPED = session_mod._MARK_ROUNDS
session_mod._MARK_ROUNDS = 1_000


@pytest.fixture(autouse=True)
def _credentials(monkeypatch, tmp_path):
    """Provide valid credentials via env so get_config() never fails."""
    env = tmp_path / "test.env"
    env.write_text("CAP_ENV=demo\nCAP_API_KEY=k\nCAP_IDENTIFIER=a@b.c\nCAP_API_PASSWORD=p\n")
    monkeypatch.setenv("CAP_ENV_FILE", str(env))
    from capital_cli.core.config import reset_config

    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    from capital_cli.core.risk import reset_risk_engine
    from capital_cli.core.state import reset_state_store

    reset_config()
    reset_state_store()
    reset_risk_engine()
    yield
    reset_config()
    reset_state_store()
    reset_risk_engine()


@pytest.fixture
def mock_session(monkeypatch):
    """Patch get_session_manager in session_cmds with an AsyncMock."""
    sm = MagicMock()
    sm.login = AsyncMock(return_value={"currentAccountId": "ACC1"})
    sm.account_id = "ACC1"
    sm.switch_account = AsyncMock(return_value={"trailingStopsEnabled": False})
    sm.ping = AsyncMock(return_value={"status": "OK"})
    sm.logout = AsyncMock(return_value=None)
    sm.ensure_logged_in = AsyncMock()
    status = MagicMock()
    status.model_dump = MagicMock(
        return_value={
            "env": "demo",
            "base_url": "https://demo-api-capital.backend-capital.com",
            "logged_in": True,
            "account_id": "ACC1",
        }
    )
    sm.get_status = MagicMock(return_value=status)
    monkeypatch.setattr("capital_cli.cli.session_cmds.get_session_manager", lambda: sm)
    return sm
