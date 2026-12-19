"""A re-login re-applies the account the user explicitly selected."""

from datetime import datetime, timedelta, timezone

import pytest

from capital_cli.core import session as session_mod
from capital_cli.core.models import SessionTokens

OWNER = session_mod.session_owner("demo", "id@example.com")
# What a record saved with the key and password of these tests carries.
MARK = session_mod.credentials_mark(OWNER, "k", "pw")


class _Resp:
    def __init__(self, payload=None, headers=None):
        self._payload = payload or {}
        self.headers = headers or {}
        self.text = "x"

    def json(self):
        return self._payload


class _Client:
    """Broker stand-in: every POST /session logs in on `broker_account`."""

    def __init__(self, broker_account="A"):
        self.broker_account = broker_account
        self.puts: list[dict] = []
        self.session_tokens = None
        self.relogin = None
        self.fail_put = False

    def set_relogin(self, cb):
        self.relogin = cb

    async def post(self, path, **_kw):
        return _Resp(
            {"currentAccountId": self.broker_account},
            {"CST": "C", "X-SECURITY-TOKEN": "X"},
        )

    async def put(self, path, json=None, **_kw):
        if self.fail_put:
            raise RuntimeError("switch failed")
        self.puts.append(json)
        self.broker_account = json["accountId"]
        return _Resp({})

    async def delete(self, path, **_kw):
        return _Resp({})


def _env(monkeypatch, tmp_path, persist=True, default=None):
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_PERSIST_SESSION", "true" if persist else "false")
    monkeypatch.setenv("CAP_ENV", "demo")
    monkeypatch.setenv("CAP_API_KEY", "k")
    monkeypatch.setenv("CAP_IDENTIFIER", "id@example.com")
    monkeypatch.setenv("CAP_API_PASSWORD", "pw")
    if default:
        monkeypatch.setenv("CAP_DEFAULT_ACCOUNT_ID", default)
    else:
        monkeypatch.delenv("CAP_DEFAULT_ACCOUNT_ID", raising=False)
    from capital_cli.core.config import reset_config
    from capital_cli.core.http_client import reset_client
    from capital_cli.core.state import reset_state_store

    reset_config()
    reset_client()
    reset_state_store()
    session_mod.reset_session_manager()


def _sm(client=None):
    sm = session_mod.SessionManager()
    sm.client = client or _Client()
    sm.client.set_relogin(sm._force_relogin)
    return sm


@pytest.fixture
def env(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    return monkeypatch, tmp_path


async def test_forced_relogin_reapplies_selection(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    assert sm.selected_account_id == "B"
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    await sm.login(force=True)
    assert sm.client.puts == [{"accountId": "B"}]
    assert sm.account_id == "B"


async def test_login_account_id_is_remembered(env):
    sm = _sm()
    await sm.login(account_id="B")
    assert sm.selected_account_id == "B"
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    await sm.login(force=True)
    assert sm.client.puts == [{"accountId": "B"}]


async def test_login_account_id_already_current_is_remembered_without_put(env):
    sm = _sm(_Client("B"))
    await sm.login(account_id="B")
    assert sm.client.puts == []
    assert sm.selected_account_id == "B"


async def test_http_client_callback_reapplies(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    await sm.client.relogin()
    assert sm.client.puts == [{"accountId": "B"}]
    assert sm.account_id == "B"


async def test_idle_expired_ensure_logged_in_reapplies(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    sm.tokens = SessionTokens(
        cst="C", x_security_token="X",
        last_used_at=datetime.now(timezone.utc) - timedelta(minutes=30),
    )
    await sm.ensure_logged_in()
    assert sm.client.puts == [{"accountId": "B"}]
    assert sm.account_id == "B"


async def test_configured_default_beats_selection(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, default="P")
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    await sm.login(force=True)
    assert sm.client.puts == [{"accountId": "P"}]


async def test_no_selection_keeps_broker_default(env):
    sm = _sm()
    await sm.login()
    await sm.login(force=True)
    assert sm.client.puts == []
    assert sm.account_id == "A"


async def test_relogin_already_on_selection_sends_no_put(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    sm.client.puts.clear()
    await sm.login(force=True)  # broker reports B again
    assert sm.client.puts == []


async def test_logout_then_login_does_not_reapply(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    await sm.logout()
    assert sm.selected_account_id is None
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    await sm.login()
    assert sm.client.puts == []


async def test_logout_without_tokens_clears_selection(env):
    sm = _sm()
    sm.selected_account_id = "B"
    await sm.logout()
    assert sm.selected_account_id is None


async def test_failed_reapply_propagates_and_keeps_selection(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"
    sm.client.fail_put = True
    with pytest.raises(RuntimeError):
        await sm.login(force=True)
    assert sm.selected_account_id == "B"
    await sm.logout()
    assert sm.selected_account_id is None


async def test_selection_persisted_and_survives_expired_tokens(env):
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    from capital_cli.core.state import get_state_store

    rec = get_state_store().load_session(OWNER)
    assert rec["selected_account_id"] == "B"
    stale = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=stale,
        account_id="B", selected_account_id="B", credentials=MARK,
    )
    sm2 = session_mod.SessionManager()
    sm2.client = _Client("A")
    sm2.client.set_relogin(sm2._force_relogin)
    assert sm2.tokens is None
    assert sm2.selected_account_id == "B"
    await sm2.ensure_logged_in()
    assert sm2.account_id == "B"
    assert sm2.client.puts == [{"accountId": "B"}]


async def test_legacy_record_without_selection_restores(env):
    from capital_cli.core.state import get_state_store

    now = datetime.now(timezone.utc).isoformat()
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=now, account_id="A", credentials=MARK,
    )
    sm = session_mod.SessionManager()
    assert sm.tokens is not None
    assert sm.selected_account_id is None


async def test_logout_clears_persisted_selection(env):
    from capital_cli.core.state import get_state_store

    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    await sm.logout()
    assert get_state_store().load_session(OWNER) is None


async def test_selection_not_restored_across_environments(env):
    from capital_cli.core.state import get_state_store

    now = datetime.now(timezone.utc).isoformat()
    live = session_mod.session_owner("live", "id@example.com")
    get_state_store().save_session(
        live, cst="C", x_security_token="X", last_used_at=now,
        account_id="B", selected_account_id="B",
        credentials=session_mod.credentials_mark(live, "k", "pw"),
    )
    sm = session_mod.SessionManager()  # demo
    assert sm.selected_account_id is None


async def test_persistence_off_keeps_selection_in_memory_only(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, persist=False)
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"
    sm.client.puts.clear()
    await sm.login(force=True)
    assert sm.client.puts == [{"accountId": "B"}]
    assert not (tmp_path / "state.json").exists()


@pytest.mark.parametrize("earlier", [None, "B"])
async def test_failed_explicit_login_leaves_selection_unchanged(env, earlier):
    sm = _sm()
    await sm.login()
    if earlier:
        await sm.switch_account(earlier)
    sm.client.broker_account = "A"
    sm.client.fail_put = True
    with pytest.raises(RuntimeError):
        await sm.login(force=True, account_id="bad")
    assert sm.selected_account_id == earlier
    sm.client.fail_put = False
    sm.client.puts.clear()
    await sm.login(force=True)
    assert sm.client.puts == ([{"accountId": earlier}] if earlier else [])


async def test_non_string_selection_in_record_is_ignored(env):
    from capital_cli.core.state import get_state_store

    now = datetime.now(timezone.utc).isoformat()
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=now,
        account_id="A", selected_account_id=["B"],  # type: ignore[arg-type]
        credentials=MARK,
    )
    sm = session_mod.SessionManager()
    assert sm.tokens is not None
    assert sm.selected_account_id is None


# --- a pinned account (CAP_DEFAULT_ACCOUNT_ID / --account) is not remembered ---


async def test_pin_without_prior_selection_is_not_remembered(monkeypatch, tmp_path):
    from capital_cli.core.state import get_state_store

    _env(monkeypatch, tmp_path, default="P")
    sm = _sm()
    await sm.login()
    assert sm.account_id == "P"
    assert sm.selected_account_id is None
    rec = get_state_store().load_session(OWNER)
    assert rec["account_id"] == "P"
    assert rec.get("selected_account_id") is None


async def test_pin_then_unpinned_process_with_expired_tokens_sends_no_put(monkeypatch, tmp_path):
    from capital_cli.core.state import get_state_store

    _env(monkeypatch, tmp_path, default="P")
    sm = _sm()
    await sm.login()
    stale = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    rec = get_state_store().load_session(OWNER)
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=stale,
        account_id=rec["account_id"], selected_account_id=rec.get("selected_account_id"), credentials=MARK,
    )
    _env(monkeypatch, tmp_path)  # same state file, no pin
    sm2 = _sm(_Client("A"))
    assert sm2.tokens is None
    await sm2.ensure_logged_in()
    assert sm2.client.puts == []
    assert sm2.account_id == "A"


async def test_pin_keeps_earlier_selection_then_unpinned_relogin_reapplies_it(
    monkeypatch, tmp_path
):
    _env(monkeypatch, tmp_path)
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    _env(monkeypatch, tmp_path, default="P")
    sm2 = _sm(_Client("A"))
    assert sm2.selected_account_id == "B"
    await sm2.login(force=True)
    assert sm2.account_id == "P"
    assert sm2.selected_account_id == "B"
    from capital_cli.core.state import get_state_store

    assert get_state_store().load_session(OWNER)["selected_account_id"] == "B"
    _env(monkeypatch, tmp_path)
    sm3 = _sm(_Client("A"))
    assert sm3.selected_account_id == "B"
    await sm3.login(force=True)
    assert sm3.client.puts == [{"accountId": "B"}]
    assert sm3.account_id == "B"


async def test_live_token_reconcile_with_pin_does_not_record_selection(monkeypatch, tmp_path):
    from capital_cli.core.state import get_state_store

    _env(monkeypatch, tmp_path, default="P")
    now = datetime.now(timezone.utc).isoformat()
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=now, account_id="A", credentials=MARK,
    )
    sm = _sm(_Client("A"))
    assert sm.tokens is not None
    await sm.ensure_logged_in()
    assert sm.client.puts == [{"accountId": "P"}]
    assert sm.account_id == "P"
    assert sm.selected_account_id is None
    assert get_state_store().load_session(OWNER).get("selected_account_id") is None


# --- switching to the account that is already active is not an error ---


class _NotDifferentClient(_Client):
    """Broker that answers PUT /session for the current account with HTTP 400."""

    def __init__(self, broker_account="A", login_reports_account=True, error_text=None):
        super().__init__(broker_account)
        self.login_reports_account = login_reports_account
        self.error_text = error_text or '{"errorCode":"error.not-different.accountId"}'

    async def post(self, path, **_kw):
        body = {"currentAccountId": self.broker_account} if self.login_reports_account else {}
        return _Resp(body, {"CST": "C", "X-SECURITY-TOKEN": "X"})

    async def put(self, path, json=None, **_kw):
        from capital_cli.core.errors import UpstreamError

        self.puts.append(json)
        if json["accountId"] == self.broker_account:
            raise UpstreamError(
                f"HTTP 400: {self.error_text}", status_code=400, response_body=self.error_text
            )
        self.broker_account = json["accountId"]
        return _Resp({"ok": True})


async def test_switch_to_already_active_account_is_success(env):
    from capital_cli.core.state import get_state_store

    sm = _sm(_NotDifferentClient("A"))
    await sm.login()
    sm.account_id = "stale"
    result = await sm.switch_account("A")
    assert result == {}
    assert sm.account_id == "A"
    assert sm.selected_account_id == "A"
    rec = get_state_store().load_session(OWNER)
    assert rec["account_id"] == "A"
    assert rec["selected_account_id"] == "A"


async def test_login_account_id_with_stale_cached_account_is_success(env):
    client = _NotDifferentClient("B", login_reports_account=False)
    sm = _sm(client)
    sm.account_id = "A"  # stale: the broker is already on B
    await sm.login(account_id="B")
    assert client.puts == [{"accountId": "B"}]
    assert sm.account_id == "B"
    assert sm.selected_account_id == "B"


async def test_pinned_switch_to_already_active_account_is_not_remembered(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, default="P")
    sm = _sm(_NotDifferentClient("P", login_reports_account=False))
    sm.account_id = "A"
    await sm.login()
    assert sm.account_id == "P"
    assert sm.selected_account_id is None


async def test_other_400_on_switch_still_raises(env):
    from capital_cli.core.errors import UpstreamError

    sm = _sm(_NotDifferentClient("A", error_text='{"errorCode":"error.invalid.accountId"}'))
    await sm.login()
    with pytest.raises(UpstreamError):
        await sm.switch_account("A")
    assert sm.selected_account_id is None


# --- the live-token reconcile returns to the remembered selection ---


def _live_cached(account_id, selected=None):
    from capital_cli.core.state import get_state_store

    now = datetime.now(timezone.utc).isoformat()
    get_state_store().save_session(
        OWNER, cst="C", x_security_token="X", last_used_at=now,
        account_id=account_id, selected_account_id=selected, credentials=MARK,
    )


async def test_unpinned_live_session_returns_to_selection_after_pinned_run(monkeypatch, tmp_path):
    from capital_cli.core.state import get_state_store

    _env(monkeypatch, tmp_path)
    sm = _sm()
    await sm.login()
    await sm.switch_account("B")
    _env(monkeypatch, tmp_path, default="P")
    sm2 = _sm(_Client("B"))
    await sm2.ensure_logged_in()  # live cached tokens: reconcile to the pin
    assert sm2.account_id == "P"
    assert sm2.selected_account_id == "B"
    rec = get_state_store().load_session(OWNER)
    assert (rec["account_id"], rec["selected_account_id"]) == ("P", "B")
    _env(monkeypatch, tmp_path)
    sm3 = _sm(_Client("P"))
    assert sm3.tokens is not None
    await sm3.ensure_logged_in()
    assert sm3.client.puts == [{"accountId": "B"}]
    assert sm3.account_id == "B"
    assert sm3.selected_account_id == "B"


async def test_unpinned_live_session_without_selection_stays_on_pinned_account(env):
    _live_cached("P")
    sm = _sm(_Client("P"))
    await sm.ensure_logged_in()
    assert sm.client.puts == []
    assert sm.account_id == "P"
    assert sm.selected_account_id is None


async def test_live_session_already_on_selection_sends_no_put(env):
    _live_cached("B", selected="B")
    sm = _sm(_Client("B"))
    await sm.ensure_logged_in()
    assert sm.client.puts == []
    assert sm.account_id == "B"


async def test_pin_beats_selection_in_live_reconcile(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, default="P")
    _live_cached("B", selected="B")
    sm = _sm(_Client("B"))
    await sm.ensure_logged_in()
    assert sm.client.puts == [{"accountId": "P"}]
    assert sm.account_id == "P"
    assert sm.selected_account_id == "B"
