"""Forced logins, and the account-safe re-login used before a non-GET retry."""

import pytest

from capital_cli.core import session as session_mod
from capital_cli.core.errors import ErrorCode, SessionError, UpstreamError
from tests.test_session_account_reapply import _Client, _env, _Resp


class _BrokerClient(_Client):
    """Counts logins and answers GET /session with the broker-side account."""

    def __init__(self, broker_account="A"):
        super().__init__(broker_account)
        self.logins = 0
        self.reported_account = None  # override what GET /session reports
        self.put_error = None

    async def post(self, path, **kw):
        self.logins += 1
        return await super().post(path, **kw)

    async def put(self, path, json=None, **kw):
        if self.put_error is not None:
            raise self.put_error
        return await super().put(path, json=json, **kw)

    async def get(self, path, **_kw):
        assert path == "/session"
        return _Resp({"accountId": self.reported_account or self.broker_account})


@pytest.fixture
def sm(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    manager = session_mod.SessionManager()
    manager.client = _BrokerClient()
    manager.client.set_relogin(manager._force_relogin)
    return manager


async def test_ensure_logged_in_force_starts_a_new_session(sm):
    await sm.login()
    assert sm.client.logins == 1
    await sm.ensure_logged_in()
    assert sm.client.logins == 1
    await sm.ensure_logged_in(force=True)
    assert sm.client.logins == 2


async def test_keep_account_relogin_on_the_default_account(sm):
    await sm.login()
    await sm._force_relogin(keep_account=True)
    assert sm.client.logins == 2
    assert sm.account_id == "A"
    assert sm.client.puts == []


async def test_keep_account_relogin_selects_the_account_again(sm):
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"  # a new session starts on the default account
    sm.client.puts.clear()

    await sm._force_relogin(keep_account=True)

    assert sm.client.puts == [{"accountId": "B"}]
    assert sm.account_id == "B"


async def test_keep_account_relogin_restores_an_unremembered_account(sm, monkeypatch):
    # Active account B without a remembered selection (e.g. set by a pin that has
    # since changed): the re-login must still end on B.
    await sm.login()
    await sm._switch("B", remember=False)
    sm.client.broker_account = "A"
    sm.client.puts.clear()

    await sm._force_relogin(keep_account=True)

    assert sm.client.puts == [{"accountId": "B"}]
    assert sm.account_id == "B"
    assert sm.selected_account_id is None


async def test_keep_account_relogin_fails_when_the_switch_fails(sm):
    await sm.login()
    await sm.switch_account("B")
    sm.client.broker_account = "A"
    sm.client.put_error = UpstreamError("HTTP 400: error.invalid.accountId", status_code=400)

    with pytest.raises(SessionError) as exc:
        await sm._force_relogin(keep_account=True)

    assert exc.value.code == ErrorCode.AUTH_FAILED
    assert "B" in exc.value.message
    assert "error.invalid.accountId" in exc.value.message
    assert "not sent again" in exc.value.message


async def test_keep_account_relogin_fails_when_the_broker_reports_another_account(sm):
    await sm.login()
    await sm.switch_account("B")
    sm.client.reported_account = "A"  # the switch "succeeded" but did not take

    with pytest.raises(SessionError) as exc:
        await sm._force_relogin(keep_account=True)

    assert exc.value.code == ErrorCode.AUTH_FAILED
    assert "account B" in exc.value.message
    assert "account A" in exc.value.message


async def test_keep_account_relogin_fails_when_the_account_was_unknown(sm):
    await sm.login()
    sm.account_id = None

    with pytest.raises(SessionError) as exc:
        await sm._force_relogin(keep_account=True)

    assert exc.value.code == ErrorCode.AUTH_FAILED
    assert sm.client.logins == 1  # nothing was attempted
