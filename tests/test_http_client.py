"""Unit tests for the Capital.com HTTP client (offline)."""

import pytest

from capital_cli import __version__
from capital_cli.core.http_client import CapitalClient


def test_client_sends_user_agent():
    client = CapitalClient()
    http = client._get_client()
    ua = http.headers.get("User-Agent", "")
    assert "capitalcom-cli" in ua
    assert __version__ in ua
    assert "github.com/SimonTarara62/capitalcom-cli" in ua


async def test_get_relogins_once_on_401(monkeypatch):
    client = CapitalClient()
    calls = {"requests": 0, "relogin": 0}

    async def fake_relogin(**_kw):
        calls["relogin"] += 1

    client.set_relogin(fake_relogin)

    class _Resp:
        def __init__(self, status):
            self.status_code = status
            self.reason_phrase = "x"
            self.text = "{}"

        def json(self):
            return {}

    async def fake_request(*a, **k):
        calls["requests"] += 1
        return _Resp(401 if calls["requests"] == 1 else 200)

    http = client._get_client()
    monkeypatch.setattr(http, "request", fake_request)

    async def _acquire(timeout=None):
        return True

    monkeypatch.setattr(client.rate_limiter, "acquire_global", _acquire)

    resp = await client.get("/positions")
    assert resp.status_code == 200
    assert calls["relogin"] == 1
    assert calls["requests"] == 2


async def test_get_without_relogin_raises_on_401(monkeypatch):
    from capital_cli.core.errors import SessionError

    client = CapitalClient()

    class _Resp:
        status_code = 401
        reason_phrase = "x"
        text = "{}"

        def json(self):
            return {}

    async def fake_request(*a, **k):
        return _Resp()

    http = client._get_client()
    monkeypatch.setattr(http, "request", fake_request)

    async def _acquire(timeout=None):
        return True

    monkeypatch.setattr(client.rate_limiter, "acquire_global", _acquire)

    with pytest.raises(SessionError):
        await client.get("/positions")


# --- 401 on a request that is not a GET ------------------------------------


class _Reply:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self.reason_phrase = "x"
        self._body = body if body is not None else {}
        self.headers = headers or {}

    @property
    def text(self):
        import json as _json

        return _json.dumps(self._body)

    def json(self):
        return self._body


def _wire(monkeypatch, replies):
    """A client whose transport answers with ``replies`` in order."""
    client = CapitalClient()
    sent: list[tuple[str, str]] = []
    queue = list(replies)

    async def fake_request(*, method, url, **_k):
        sent.append((method, url))
        return queue.pop(0)

    monkeypatch.setattr(client._get_client(), "request", fake_request)

    async def _acquire(timeout=None):
        return True

    for name in ("acquire_global", "acquire_trading", "acquire_session"):
        monkeypatch.setattr(client.rate_limiter, name, _acquire)
    return client, sent


def _relogin_recorder(client, error=None):
    calls: list[bool] = []

    async def relogin(*, keep_account=False, **_kw):
        calls.append(keep_account)
        if error is not None:
            raise error

    client.set_relogin(relogin)
    return calls


@pytest.mark.parametrize(
    ("verb", "path"),
    [("post", "/positions"), ("put", "/positions/D1"), ("delete", "/workingorders/D1")],
)
async def test_non_get_401_relogins_on_the_same_account_and_retries_once(monkeypatch, verb, path):
    client, sent = _wire(monkeypatch, [_Reply(401), _Reply(200, {"dealReference": "r"})])
    calls = _relogin_recorder(client)

    kwargs = {} if verb == "delete" else {"json": {"x": 1}}
    resp = await getattr(client, verb)(path, **kwargs)

    assert resp.status_code == 200
    assert calls == [True]  # the account-safe re-login
    assert sent == [(verb.upper(), path), (verb.upper(), path)]


async def test_non_get_is_not_retried_when_the_account_cannot_be_restored(monkeypatch):
    from capital_cli.core.errors import SessionError

    client, sent = _wire(monkeypatch, [_Reply(401), _Reply(200)])
    _relogin_recorder(client, error=SessionError("no account", code="AUTH_FAILED"))

    with pytest.raises(SessionError) as exc:
        await client.post("/positions", json={"x": 1}, rate_limit_type="trading")

    assert exc.value.code == "AUTH_FAILED"
    assert sent == [("POST", "/positions")]  # never sent again


async def test_non_get_second_401_raises_without_another_login(monkeypatch):
    from capital_cli.core.errors import SessionError

    client, sent = _wire(monkeypatch, [_Reply(401), _Reply(401)])
    calls = _relogin_recorder(client)

    with pytest.raises(SessionError) as exc:
        await client.post("/positions", json={"x": 1})

    assert exc.value.code == "AUTH_FAILED"
    assert calls == [True]
    assert len(sent) == 2


@pytest.mark.parametrize("verb", ["post", "put", "delete"])
async def test_session_endpoint_is_never_retried(monkeypatch, verb):
    from capital_cli.core.errors import SessionError

    client, sent = _wire(monkeypatch, [_Reply(401), _Reply(200)])
    calls = _relogin_recorder(client)

    kwargs = {} if verb == "delete" else {"json": {"x": 1}}
    with pytest.raises(SessionError):
        await getattr(client, verb)("/session", **kwargs)

    assert calls == []
    assert len(sent) == 1


async def test_non_get_403_is_not_retried(monkeypatch):
    from capital_cli.core.errors import SessionError

    client, sent = _wire(monkeypatch, [_Reply(403), _Reply(200)])
    calls = _relogin_recorder(client)

    with pytest.raises(SessionError):
        await client.post("/positions", json={"x": 1})

    assert calls == []
    assert len(sent) == 1


async def test_get_401_still_uses_the_plain_relogin(monkeypatch):
    client, sent = _wire(monkeypatch, [_Reply(401), _Reply(200)])
    calls = _relogin_recorder(client)

    await client.get("/positions")

    assert calls == [False]
    assert len(sent) == 2


# --- broker rate limit (HTTP 429 / error.too-many.requests) ----------------


@pytest.mark.parametrize(
    "reply",
    [
        _Reply(429, {"errorCode": "error.too-many.requests"}),
        _Reply(429, {}),
        _Reply(400, {"errorCode": "error.too-many.requests"}),
    ],
)
async def test_broker_rate_limit_has_its_own_error_code(monkeypatch, reply):
    from capital_cli.core.errors import ErrorCode, RateLimitedError, UpstreamError

    client, _ = _wire(monkeypatch, [reply])

    with pytest.raises(RateLimitedError) as exc:
        await client.post("/positions", json={"x": 1}, rate_limit_type="trading")

    assert exc.value.code == ErrorCode.RATE_LIMITED == "RATE_LIMITED"
    assert isinstance(exc.value, UpstreamError)  # existing handlers keep working
    assert exc.value.details["status_code"] == reply.status_code
    assert f"HTTP {reply.status_code}" in exc.value.message


async def test_broker_rate_limit_keeps_the_broker_code_in_the_message(monkeypatch):
    from capital_cli.core.errors import RateLimitedError

    client, _ = _wire(monkeypatch, [_Reply(429, {"errorCode": "error.too-many.requests"})])

    with pytest.raises(RateLimitedError) as exc:
        await client.put("/workingorders/D1", json={"level": 1})

    assert "error.too-many.requests" in exc.value.message
    assert exc.value.details["broker_error_code"] == "error.too-many.requests"


@pytest.mark.parametrize("verb", ["get", "post", "put", "delete"])
async def test_broker_rate_limit_is_never_retried(monkeypatch, verb):
    from capital_cli.core.errors import RateLimitedError

    client, sent = _wire(
        monkeypatch, [_Reply(429, {"errorCode": "error.too-many.requests"}), _Reply(200)]
    )
    calls = _relogin_recorder(client)

    with pytest.raises(RateLimitedError):
        await getattr(client, verb)("/positions")

    assert len(sent) == 1
    assert calls == []


def test_rate_limited_order_releases_the_preview_claim():
    from capital_cli.core.errors import RateLimitedError
    from capital_cli.core.risk import order_definitely_not_accepted

    exc = RateLimitedError("HTTP 429: error.too-many.requests", status_code=429)
    assert order_definitely_not_accepted(exc) is True


@pytest.mark.parametrize("status", [500, 502, 503, 504])
@pytest.mark.parametrize("verb", ["get", "post", "put", "delete"])
async def test_a_5xx_that_names_the_rate_limit_may_have_been_processed(monkeypatch, verb, status):
    """A 4xx says the broker refused a change. A 5xx does not, whatever code its body has."""
    from capital_cli.core.errors import ErrorCode, RateLimitedError
    from capital_cli.core.http_client import _MAY_BE_PROCESSED
    from capital_cli.core.risk import order_definitely_not_accepted

    client, sent = _wire(
        monkeypatch, [_Reply(status, {"errorCode": "error.too-many.requests"}), _Reply(200)]
    )

    kwargs = {"json": {"x": 1}} if verb in ("post", "put") else {}
    with pytest.raises(RateLimitedError) as exc:
        await getattr(client, verb)("/positions/D1", **kwargs)

    assert exc.value.code == ErrorCode.RATE_LIMITED
    assert exc.value.details["status_code"] == status
    assert exc.value.details["broker_error_code"] == "error.too-many.requests"
    assert "rate limit" in exc.value.message
    assert exc.value.message.endswith(_MAY_BE_PROCESSED) == (verb != "get")
    assert exc.value.message.count(_MAY_BE_PROCESSED) == (verb != "get")
    assert len(sent) == 1  # never sent again
    # The order keeps its preview and its place in the day's count.
    assert order_definitely_not_accepted(exc.value) is False


@pytest.mark.parametrize("verb", ["post", "put", "delete"])
async def test_a_5xx_rate_limit_on_a_session_call_is_not_called_processed(monkeypatch, verb):
    """Logging in, switching the account and logging out change nothing that could be doubled."""
    from capital_cli.core.errors import RateLimitedError

    client, sent = _wire(
        monkeypatch, [_Reply(503, {"errorCode": "error.too-many.requests"}), _Reply(200)]
    )

    kwargs = {"json": {"x": 1}} if verb in ("post", "put") else {}
    with pytest.raises(RateLimitedError) as exc:
        await getattr(client, verb)("/session", **kwargs)

    assert exc.value.details["status_code"] == 503
    assert "may have processed" not in exc.value.message
    assert len(sent) == 1


@pytest.mark.parametrize(
    "reply",
    [
        _Reply(429, {"errorCode": "error.too-many.requests"}),
        _Reply(429, {}),
        _Reply(400, {"errorCode": "error.too-many.requests"}),
    ],
)
@pytest.mark.parametrize("verb", ["post", "put", "delete"])
async def test_a_4xx_rate_limit_is_a_refusal(monkeypatch, verb, reply):
    from capital_cli.core.errors import RateLimitedError
    from capital_cli.core.http_client import WAIT_BEFORE_REPEATING
    from capital_cli.core.risk import order_definitely_not_accepted

    client, _ = _wire(monkeypatch, [reply])

    kwargs = {"json": {"x": 1}} if verb in ("post", "put") else {}
    with pytest.raises(RateLimitedError) as exc:
        await getattr(client, verb)("/positions/D1", **kwargs)

    assert "may have processed" not in exc.value.message
    assert exc.value.message.endswith(WAIT_BEFORE_REPEATING)
    assert order_definitely_not_accepted(exc.value) is True


def test_local_rate_limit_code_is_unchanged():
    from capital_cli.core.errors import ErrorCode, RateLimitError

    assert RateLimitError().code == ErrorCode.RATE_LIMITED_LOCAL == "RATE_LIMITED_LOCAL"


# --- auth failures keep the broker's error code ----------------------------


async def test_auth_failure_keeps_the_broker_error_code(monkeypatch):
    from capital_cli.core.errors import SessionError

    client, _ = _wire(monkeypatch, [_Reply(401, {"errorCode": "error.invalid.details"})])

    with pytest.raises(SessionError) as exc:
        await client.post("/session", json={}, rate_limit_type="session")

    assert exc.value.code == "AUTH_FAILED"
    assert exc.value.message == "Authentication failed: 401 (error.invalid.details)"
    assert exc.value.details == {
        "status_code": 401,
        "broker_error_code": "error.invalid.details",
    }


async def test_invalid_api_key_explains_the_one_minute_block(monkeypatch):
    from capital_cli.core.errors import SessionError

    client, _ = _wire(monkeypatch, [_Reply(401, {"errorCode": "error.invalid.api.key"})])

    with pytest.raises(SessionError) as exc:
        await client.post("/session", json={}, rate_limit_type="session")

    message = exc.value.message
    assert message.startswith("Authentication failed: 401 (error.invalid.api.key).")
    assert "does not exist or is paused" in message
    assert "up to a minute" in message
    assert exc.value.details["broker_error_code"] == "error.invalid.api.key"


async def test_auth_failure_without_a_broker_code_is_unchanged(monkeypatch):
    from capital_cli.core.errors import SessionError

    client, _ = _wire(monkeypatch, [_Reply(403, {})])

    with pytest.raises(SessionError) as exc:
        await client.post("/session", json={}, rate_limit_type="session")

    assert exc.value.message == "Authentication failed: 403"
    assert exc.value.details == {"status_code": 403}


# ----- an answer that is no success and no error status -----


@pytest.mark.parametrize("status", [300, 301, 302, 303, 304, 307, 308])
@pytest.mark.parametrize("verb", ["get", "post", "put", "delete"])
async def test_a_redirect_is_an_error_and_is_not_followed(monkeypatch, verb, status):
    from capital_cli.core.errors import ErrorCode, UpstreamError

    target = "https://elsewhere.example/login?next=%2Fwatchlists"
    client, sent = _wire(monkeypatch, [_Reply(status, headers={"location": target})])

    kwargs = {"json": {"x": 1}} if verb in ("post", "put") else {}
    with pytest.raises(UpstreamError) as exc:
        await getattr(client, verb)("/watchlists/12", **kwargs)

    assert exc.value.code == ErrorCode.UPSTREAM_ERROR
    assert exc.value.details["status_code"] == status
    assert f"HTTP {status}" in exc.value.message
    assert "redirect" in exc.value.message
    assert "elsewhere.example" in exc.value.message
    assert "next=" not in exc.value.message and "/login" not in exc.value.message
    assert sent == [(verb.upper(), "/watchlists/12")]
    # Only a 4xx says that the broker refused a change.
    assert ("may have processed" in exc.value.message) == (verb != "get")


async def test_a_redirect_without_a_target_is_an_error_too(monkeypatch):
    from capital_cli.core.errors import UpstreamError

    client, _ = _wire(monkeypatch, [_Reply(302)])

    with pytest.raises(UpstreamError) as exc:
        await client.delete("/watchlists/12")

    assert "HTTP 302" in exc.value.message and "redirect" in exc.value.message


async def test_a_redirect_names_a_lookalike_host_in_its_ascii_form(monkeypatch):
    """Shown decoded, a host in other letters can read like a known one."""
    from capital_cli.core.errors import UpstreamError

    reply = _Reply(302, headers={"location": "https://xn--80ak6aa92e.com/login?next=x"})
    client, _ = _wire(monkeypatch, [reply])

    with pytest.raises(UpstreamError) as exc:
        await client.delete("/watchlists/12")

    assert "to xn--80ak6aa92e.com," in exc.value.message
    assert exc.value.message.isascii() and "login" not in exc.value.message


async def test_a_redirect_names_only_the_start_of_a_very_long_host(monkeypatch):
    from capital_cli.core.errors import UpstreamError

    host = ".".join(["a" * 60] * 5) + ".example"
    client, _ = _wire(monkeypatch, [_Reply(302, headers={"location": f"https://{host}/"})])

    with pytest.raises(UpstreamError) as exc:
        await client.delete("/watchlists/12")

    assert host[:100] + "..." in exc.value.message and host[:101] not in exc.value.message


@pytest.mark.parametrize("status", [200, 201, 204])
async def test_every_2xx_answer_is_a_success(monkeypatch, status):
    client, _ = _wire(monkeypatch, [_Reply(status)])

    assert (await client.delete("/watchlists/12")).status_code == status


def test_the_client_itself_never_follows_a_redirect():
    assert CapitalClient()._get_client().follow_redirects is False


def test_a_redirected_order_keeps_the_preview_claim():
    """Not a 4xx: nothing says that the broker refused the order."""
    from capital_cli.core.errors import UpstreamError
    from capital_cli.core.risk import order_definitely_not_accepted

    assert not order_definitely_not_accepted(UpstreamError("HTTP 302: x", status_code=302))
