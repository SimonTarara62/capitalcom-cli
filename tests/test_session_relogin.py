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

    async def request(self, method, path, **_kw):
        assert (method, path) == ("GET", "/session")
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


# --- concurrency: requests that fail while a re-login is in flight ----------

_STEP = 0.05


class _SlowBroker(_Broker):
    """Every round trip takes a moment, so requests overlap with a re-login."""

    def __init__(self):
        super().__init__()
        self.logins = 0

    async def request(self, *, method, url, json=None, headers=None, **_k):
        import asyncio

        await asyncio.sleep(_STEP)
        if (method, url) == ("PUT", "/session"):
            await asyncio.sleep(2 * _STEP)  # the switch is the slow part of a login
        if (method, url) == ("POST", "/session"):
            self.logins += 1
            new = f"slow{self.logins}"
            self.sessions[new] = "A"
            return _Http(200, {"currentAccountId": "A"}, {"CST": new, "X-SECURITY-TOKEN": "x"})
        if (method, url) == ("GET", "/positions"):
            cst = (headers or {}).get("CST")
            return _Http(200 if cst in self.sessions else 401, {})
        return await super().request(method=method, url=url, json=json, headers=headers)


@pytest.fixture
def slow(monkeypatch, tmp_path):
    from capital_cli.core.http_client import get_client
    from capital_cli.core.rate_limit import reset_rate_limiter

    _env(monkeypatch, tmp_path)
    reset_rate_limiter()
    broker = _SlowBroker()
    client = get_client()
    monkeypatch.setattr(client._get_client(), "request", broker.request)

    async def _acquire(timeout=None):
        return True

    for name in ("acquire_global", "acquire_trading", "acquire_session"):
        monkeypatch.setattr(client.rate_limiter, name, _acquire)
    manager = session_mod.get_session_manager()
    yield manager, client, broker
    session_mod.reset_session_manager()


def _order(client, tag):
    return client.post("/positions", json={"epic": tag}, rate_limit_type="trading")


@pytest.mark.parametrize("first", ["get", "post"])
async def test_order_failing_during_another_relogin_stays_on_the_selected_account(slow, first):
    import asyncio

    manager, client, broker = slow
    await manager.login()
    await manager.switch_account("B")
    broker.revoke_all()
    logins_before = broker.logins

    async def later():
        # Sent with the old tokens; its 401 arrives while the first request's
        # re-login is between "logged in on A" and "switched to B".
        await asyncio.sleep(1.5 * _STEP)
        return await _order(client, "SECOND")

    opener = client.get("/positions") if first == "get" else _order(client, "FIRST")
    await asyncio.gather(opener, later())

    assert set(broker.orders) == {"B"}, broker.orders
    assert broker.logins == logins_before + 1  # one new session for both requests


async def test_requests_wait_while_a_login_is_selecting_the_account(slow):
    import asyncio

    manager, client, broker = slow
    await manager.login()
    await manager.switch_account("B")

    async def order_mid_login():
        await asyncio.sleep(1.5 * _STEP)  # the new session exists, still on A
        return await _order(client, "MID")

    await asyncio.gather(manager.login(force=True), order_mid_login())

    assert broker.orders == ["B"]


async def test_parallel_failures_share_one_new_session(slow):
    import asyncio

    manager, client, broker = slow
    await manager.login()
    broker.revoke_all()
    logins_before = broker.logins

    await asyncio.gather(*(client.get("/positions") for _ in range(4)))

    assert broker.logins == logins_before + 1


async def test_order_is_not_retried_when_the_account_changed_meanwhile(slow):
    import asyncio

    manager, client, broker = slow
    await manager.login()
    await manager.switch_account("B")
    broker.revoke_all()

    async def renew_and_switch_away():
        await client.get("/positions")  # renews the session (on B)
        await manager.switch_account("A")  # an explicit switch while the order is in flight

    async def order():
        await asyncio.sleep(0.5 * _STEP)
        # hold the 401 back until the switch above is done
        return await _order(client, "LATE")

    original = broker.request

    async def delayed(*, method, url, **kw):
        resp = await original(method=method, url=url, **kw)
        if (method, url) == ("POST", "/positions") and resp.status_code == 401:
            await asyncio.sleep(8 * _STEP)
        return resp

    client._get_client().request = delayed
    results = await asyncio.gather(renew_and_switch_away(), order(), return_exceptions=True)

    assert isinstance(results[1], SessionError), results[1]
    assert results[1].code == ErrorCode.AUTH_FAILED
    assert broker.orders == []


async def test_rate_limit_during_the_relogin_stays_rate_limited(live):
    from capital_cli.core.errors import RateLimitedError

    manager, client, broker = live
    await manager.login()
    broker.revoke_all()
    original = broker.request

    async def limited(*, method, url, **kw):
        if (method, url) == ("POST", "/session"):
            return _Http(429, {"errorCode": "error.too-many.requests"})
        return await original(method=method, url=url, **kw)

    client._get_client().request = limited

    with pytest.raises(RateLimitedError) as exc:
        await _order(client, "X")

    assert exc.value.code == ErrorCode.RATE_LIMITED
    assert broker.orders == []
