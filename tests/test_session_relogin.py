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


# --- end to end: real SessionManager + real CapitalClient, scripted broker ---


class _Http:
    def __init__(self, status, body=None, headers=None):
        import json as _json

        self.status_code = status
        self.reason_phrase = "x"
        self._body = body if body is not None else {}
        self.text = _json.dumps(self._body)
        self.headers = headers or {}

    def json(self):
        return self._body


class _Broker:
    """Sessions start on account A; an order is booked on the session's account."""

    def __init__(self):
        self.sessions: dict[str, str] = {}  # CST -> active account
        self.orders: list[str] = []  # account each accepted order landed on
        self.order_attempts = 0
        self.refuse_switch = False

    def revoke_all(self):
        self.sessions.clear()

    async def request(self, *, method, url, json=None, headers=None, **_k):
        cst = (headers or {}).get("CST")
        if (method, url) == ("POST", "/session"):
            new = f"cst{len(self.sessions) + len(self.orders) + self.order_attempts + 1}"
            self.sessions[new] = "A"
            return _Http(200, {"currentAccountId": "A"}, {"CST": new, "X-SECURITY-TOKEN": "x"})
        if cst not in self.sessions:
            if url == "/positions":
                self.order_attempts += 1
            return _Http(401, {"errorCode": "error.invalid.session.token"})
        if (method, url) == ("PUT", "/session"):
            if self.refuse_switch:
                return _Http(400, {"errorCode": "error.invalid.accountId"})
            self.sessions[cst] = json["accountId"]
            return _Http(200, {})
        if (method, url) == ("GET", "/session"):
            return _Http(200, {"accountId": self.sessions[cst]})
        if (method, url) == ("POST", "/positions"):
            self.order_attempts += 1
            self.orders.append(self.sessions[cst])
            return _Http(200, {"dealReference": "ref"})
        raise AssertionError(f"unexpected request {method} {url}")


@pytest.fixture
def live(monkeypatch, tmp_path):
    from capital_cli.core.http_client import get_client
    from capital_cli.core.rate_limit import reset_rate_limiter

    _env(monkeypatch, tmp_path)
    reset_rate_limiter()
    broker = _Broker()
    client = get_client()
    monkeypatch.setattr(client._get_client(), "request", broker.request)
    manager = session_mod.get_session_manager()
    yield manager, client, broker
    session_mod.reset_session_manager()


async def test_retried_order_lands_on_the_selected_account(live):
    manager, client, broker = live
    await manager.login()
    await manager.switch_account("B")
    broker.revoke_all()  # the session ends on the broker side

    resp = await client.post("/positions", json={"epic": "GOLD"}, rate_limit_type="trading")

    assert resp.json() == {"dealReference": "ref"}
    assert broker.orders == ["B"]
    assert broker.order_attempts == 2  # the rejected one, then the retry


async def test_order_is_not_retried_when_the_account_cannot_be_selected_again(live):
    manager, client, broker = live
    await manager.login()
    await manager.switch_account("B")
    broker.revoke_all()
    broker.refuse_switch = True

    with pytest.raises(SessionError) as exc:
        await client.post("/positions", json={"epic": "GOLD"}, rate_limit_type="trading")

    assert exc.value.code == ErrorCode.AUTH_FAILED
    assert broker.orders == []
    assert broker.order_attempts == 1  # only the rejected request was sent


# --- login failures ---------------------------------------------------------


@pytest.mark.parametrize("broker_code", ["error.invalid.details", "error.invalid.api.key"])
async def test_login_failure_carries_the_broker_error_code(live, monkeypatch, broker_code):
    manager, client, _ = live

    async def rejected(**_k):
        return _Http(401, {"errorCode": broker_code})

    monkeypatch.setattr(client._get_client(), "request", rejected)

    with pytest.raises(SessionError) as exc:
        await manager.login()

    assert exc.value.code == ErrorCode.AUTH_FAILED
    assert broker_code in exc.value.message
    assert exc.value.details["broker_error_code"] == broker_code
    assert manager.tokens is None


# --- account switch listeners ------------------------------------------------


async def test_account_switch_notifies_listeners(sm):
    seen: list[str] = []

    async def listener() -> None:
        seen.append(sm.account_id)

    sm.add_account_switch_listener(listener)
    await sm.login()
    assert seen == []
    await sm.switch_account("B")
    assert seen == ["B"]


async def test_switch_to_the_active_account_does_not_notify(sm):
    seen: list[str] = []

    async def listener() -> None:
        seen.append("called")

    sm.add_account_switch_listener(listener)
    await sm.login()
    sm.client.put_error = UpstreamError("HTTP 400: error.not-different.accountId", status_code=400)
    await sm.switch_account("A")
    assert seen == []


async def test_a_failing_listener_does_not_fail_the_switch(sm):
    async def listener() -> None:
        raise RuntimeError("stream is gone")

    sm.add_account_switch_listener(listener)
    await sm.login()
    await sm.switch_account("B")
    assert sm.account_id == "B"
