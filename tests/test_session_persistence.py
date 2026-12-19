"""Issue #10: session tokens persist across invocations via the state file."""

import sys
from datetime import datetime, timedelta, timezone

import pytest

from capital_cli.core import session as session_mod
from capital_cli.core.state import StateStore

OWNER = session_mod.session_owner("demo", "id@example.com")
# What a record saved with the key and password of these tests carries.
MARK = session_mod.credentials_mark(OWNER, "k", "pw")


def _store(tmp_path):
    return StateStore(path=tmp_path / "state.json")


def test_save_load_clear_roundtrip(tmp_path):
    store = _store(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    store.save_session(OWNER, cst="CST1", x_security_token="XST1", last_used_at=now, account_id="ACC1", credentials=MARK)
    got = store.load_session(OWNER)
    assert got is not None
    assert got["cst"] == "CST1"
    assert got["x_security_token"] == "XST1"
    assert got["account_id"] == "ACC1"
    store.clear_session(OWNER)
    assert store.load_session(OWNER) is None


def test_load_is_env_scoped(tmp_path):
    store = _store(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    store.save_session(OWNER, cst="C", x_security_token="X", last_used_at=now, account_id=None, credentials=MARK)
    assert store.load_session(session_mod.session_owner("live", "id@example.com")) is None
    assert store.load_session(OWNER) is not None


@pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX file mode semantics not applicable on Windows"
)
def test_file_is_chmod_600(tmp_path):
    store = _store(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    store.save_session(OWNER, cst="C", x_security_token="X", last_used_at=now, account_id=None, credentials=MARK)
    mode = (tmp_path / "state.json").stat().st_mode & 0o777
    assert mode == 0o600


def _reset_singletons():
    from capital_cli.core.config import reset_config
    from capital_cli.core.http_client import reset_client
    from capital_cli.core.state import reset_state_store

    reset_config()
    reset_client()
    reset_state_store()
    session_mod.reset_session_manager()


def test_session_manager_restores_cached_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_PERSIST_SESSION", "true")
    monkeypatch.setenv("CAP_ENV", "demo")
    monkeypatch.setenv("CAP_API_KEY", "k")
    monkeypatch.setenv("CAP_IDENTIFIER", "id@example.com")
    monkeypatch.setenv("CAP_API_PASSWORD", "pw")
    _reset_singletons()
    from capital_cli.core.state import get_state_store
    now = datetime.now(timezone.utc).isoformat()
    get_state_store().save_session(OWNER, cst="CST1", x_security_token="XST1", last_used_at=now, account_id="ACC1", credentials=MARK)
    sm = session_mod.get_session_manager()
    assert sm.tokens is not None
    assert sm.tokens.cst == "CST1"
    assert sm.account_id == "ACC1"
    assert sm.tokens.is_expired() is False


def test_expired_cached_session_is_ignored_and_cleared(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_PERSIST_SESSION", "true")
    monkeypatch.setenv("CAP_ENV", "demo")
    monkeypatch.setenv("CAP_API_KEY", "k")
    monkeypatch.setenv("CAP_IDENTIFIER", "id@example.com")
    monkeypatch.setenv("CAP_API_PASSWORD", "pw")
    _reset_singletons()
    from capital_cli.core.state import get_state_store
    stale = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    get_state_store().save_session(OWNER, cst="OLD", x_security_token="OLD", last_used_at=stale, account_id="ACC1", credentials=MARK)
    sm = session_mod.get_session_manager()
    assert sm.tokens is None
    assert get_state_store().load_session(OWNER) is None


async def test_ensure_logged_in_reconciles_account_on_restored_session(tmp_path, monkeypatch):
    """FIX 1: a restored, still-valid session must switch to the requested account."""
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_PERSIST_SESSION", "true")
    monkeypatch.setenv("CAP_ENV", "demo")
    monkeypatch.setenv("CAP_API_KEY", "k")
    monkeypatch.setenv("CAP_IDENTIFIER", "id@example.com")
    monkeypatch.setenv("CAP_API_PASSWORD", "pw")
    monkeypatch.setenv("CAP_DEFAULT_ACCOUNT_ID", "ACC_B")
    _reset_singletons()
    from capital_cli.core.state import get_state_store
    now = datetime.now(timezone.utc).isoformat()
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=now, account_id="ACC_A", credentials=MARK,
    )
    sm = session_mod.get_session_manager()
    assert sm.tokens is not None
    assert sm.tokens.is_expired() is False
    assert sm.account_id == "ACC_A"

    switched_to: list[tuple[str, bool]] = []

    async def fake_switch(account_id: str, *, remember: bool):
        switched_to.append((account_id, remember))
        sm.account_id = account_id
        return {}, True

    monkeypatch.setattr(sm, "_switch_locked", fake_switch)

    await sm.ensure_logged_in()

    # The pin is applied but not remembered as the user's selection.
    assert switched_to == [("ACC_B", False)]


def test_corrupt_last_used_at_does_not_brick_cli(tmp_path, monkeypatch):
    """FIX 2: a corrupt last_used_at must be treated as no cached session, not raise."""
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_PERSIST_SESSION", "true")
    monkeypatch.setenv("CAP_ENV", "demo")
    monkeypatch.setenv("CAP_API_KEY", "k")
    monkeypatch.setenv("CAP_IDENTIFIER", "id@example.com")
    monkeypatch.setenv("CAP_API_PASSWORD", "pw")
    _reset_singletons()
    from capital_cli.core.state import get_state_store
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at="not-a-date", account_id="ACC1", credentials=MARK,
    )
    sm = session_mod.get_session_manager()
    assert sm.tokens is None
    assert get_state_store().load_session(OWNER) is None
