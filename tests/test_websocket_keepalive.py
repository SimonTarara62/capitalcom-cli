"""WebSocket keep-alive and reconnect rules (offline; no network)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from capital_cli.core import websocket_client as ws_mod
from capital_cli.core.models import SessionTokens
from capital_cli.core.websocket_client import WebSocketClient


def _client_with_last_ping(seconds_ago: float) -> WebSocketClient:
    client = WebSocketClient()
    client._last_ping = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return client


def test_ping_interval_is_60_seconds():
    assert ws_mod.WS_PING_INTERVAL_S == 60


async def test_pings_once_the_interval_has_passed():
    assert await _client_with_last_ping(61)._should_ping() is True


async def test_does_not_ping_before_the_interval():
    assert await _client_with_last_ping(59)._should_ping() is False


# --- reconnect rules -------------------------------------------------------

_REAL_SLEEP = asyncio.sleep


class _FakeConn:
    """One WebSocket connection: scripted recv results, records what is sent."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def recv(self) -> str:
        if not self._script:
            await _REAL_SLEEP(0.005)
            raise asyncio.TimeoutError
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self) -> None:
        self.closed = True


class _FakeSessionManager:
    """Hands out a new token pair on every forced login."""

    def __init__(self) -> None:
        self.logins = 0
        self.calls: list[bool] = []
        self.client = type("C", (), {"session_tokens": None})()
        self._issue()

    def _issue(self) -> None:
        self.logins += 1
        self.client.session_tokens = SessionTokens(
            cst=f"cst{self.logins}", x_security_token=f"sec{self.logins}"
        )

    async def ensure_logged_in(self, *, force: bool = False) -> None:
        self.calls.append(force)
        if force:
            self._issue()

    def get_status(self) -> Any:
        return type("S", (), {"logged_in": True})()


def _quote(epic: str = "GOLD") -> str:
    return json.dumps({"destination": "quote", "payload": {"epic": epic, "bid": 1.0, "ofr": 2.0}})


def _ohlc(epic: str = "GOLD") -> str:
    payload = {"epic": epic, "resolution": "MINUTE", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "t": 0}
    return json.dumps({"destination": "ohlc.event", "payload": payload})


_INVALID_SESSION = json.dumps(
    {
        "status": "ERROR",
        "destination": "marketData.subscribe",
        "correlationId": "1",
        "payload": {"errorCode": "error.invalid.session.token"},
    }
)


def _closed(code: int | None, reason: str = "") -> ConnectionClosedError:
    return ConnectionClosedError(Close(code, reason) if code is not None else None, None)


@pytest.fixture
def harness(monkeypatch):
    """A WebSocketClient wired to scripted connections and a fake session."""
    from capital_cli.core.config import reset_config

    monkeypatch.setenv("CAP_WS_ENABLED", "true")
    reset_config()

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(ws_mod.asyncio, "sleep", _no_sleep)

    def _build(*scripts: list[Any]):
        conns = [_FakeConn(s) for s in scripts]
        opened: list[tuple[_FakeConn, dict[str, str]]] = []

        async def _connect(_url: str, **kw: Any) -> _FakeConn:
            conn = conns[len(opened)]
            opened.append((conn, kw["additional_headers"]))
            return conn

        monkeypatch.setattr(ws_mod.websockets, "connect", _connect)
        client = WebSocketClient()
        session = _FakeSessionManager()
        client.session_manager = session  # type: ignore[assignment]
        return client, session, opened

    return _build


def _subscribes(conn: _FakeConn, destination: str = "marketData.subscribe") -> list[dict]:
    return [m for m in conn.sent if m["destination"] == destination]


async def _run_prices(client: WebSocketClient, epics: list[str]) -> list[str]:
    await client.connect()
    await client.subscribe(epics)
    return [t.epic async for t in client.stream(duration=0.2)]


async def test_close_1008_logs_in_again_before_reconnecting(harness):
    client, session, opened = harness([_closed(1008, "session revoked")], [_quote()])

    assert await _run_prices(client, ["GOLD"]) == ["GOLD"]

    assert session.calls == [False, True]
    assert opened[1][1] == {"CST": "cst2", "X-SECURITY-TOKEN": "sec2"}
    resub = _subscribes(opened[1][0])
    assert [m["payload"]["epics"] for m in resub] == [["GOLD"]]
    assert resub[0]["cst"] == "cst2"


async def test_session_revoked_reason_alone_forces_a_login(harness):
    client, session, _ = harness([_closed(1000, "session revoked")], [_quote()])

    await _run_prices(client, ["GOLD"])

    assert session.calls == [False, True]


async def test_invalid_session_token_message_forces_a_login(harness):
    client, session, opened = harness([_INVALID_SESSION], [_quote()])

    assert await _run_prices(client, ["GOLD"]) == ["GOLD"]

    assert session.calls == [False, True]
    assert opened[0][0].closed is True
    assert _subscribes(opened[1][0])[0]["securityToken"] == "sec2"


@pytest.mark.parametrize("code", [4500, 1006, None])
async def test_other_close_codes_reconnect_with_the_current_tokens(harness, code):
    client, session, opened = harness([_closed(code)], [_quote()])

    assert await _run_prices(client, ["GOLD"]) == ["GOLD"]

    assert session.calls == [False, False]
    assert opened[1][1] == {"CST": "cst1", "X-SECURITY-TOKEN": "sec1"}
    assert [m["payload"]["epics"] for m in _subscribes(opened[1][0])] == [["GOLD"]]


async def test_ohlc_stream_logs_in_again_on_1008(harness):
    client, session, opened = harness([_closed(1008, "session revoked")], [_ohlc()])

    await client.connect()
    await client.subscribe_ohlc(["GOLD"], ["MINUTE"], "classic")
    bars = [b.epic async for b in client.stream_ohlc(duration=0.2)]

    assert bars == ["GOLD"]
    assert session.calls == [False, True]
    resub = _subscribes(opened[1][0], "OHLCMarketData.subscribe")
    assert resub[0]["payload"] == {"epics": ["GOLD"], "resolutions": ["MINUTE"], "type": "classic"}
    assert resub[0]["cst"] == "cst2"


async def test_ohlc_stream_handles_invalid_session_token_message(harness):
    client, session, _ = harness([_INVALID_SESSION], [_ohlc()])

    await client.connect()
    await client.subscribe_ohlc(["GOLD"], ["MINUTE"], "classic")
    bars = [b.epic async for b in client.stream_ohlc(duration=0.2)]

    assert bars == ["GOLD"]
    assert session.calls == [False, True]


async def test_revoked_session_still_gives_up_after_three_attempts(harness):
    from capital_cli.core.errors import UpstreamError

    revoked = [_closed(1008, "session revoked")]
    client, session, _ = harness(revoked, list(revoked), list(revoked), list(revoked))

    with pytest.raises(UpstreamError):
        await _run_prices(client, ["GOLD"])
    assert session.calls == [False, True, True, True]


# --- account switch: subscriptions are repeated ------------------------------


async def test_resubscribe_repeats_price_and_candle_subscriptions(harness):
    client, _, opened = harness([])
    await client.connect()
    await client.subscribe(["GOLD", "SILVER"])
    await client.subscribe_ohlc(["GOLD"], ["MINUTE"], "classic")
    conn = opened[0][0]
    conn.sent.clear()

    await client.resubscribe()

    assert sorted(_subscribes(conn)[0]["payload"]["epics"]) == ["GOLD", "SILVER"]
    assert _subscribes(conn, "OHLCMarketData.subscribe")[0]["payload"] == {
        "epics": ["GOLD"],
        "resolutions": ["MINUTE"],
        "type": "classic",
    }


async def test_resubscribe_without_a_connection_does_nothing(harness):
    client, _, opened = harness([])
    await client.resubscribe()
    assert opened == []


async def test_resubscribe_with_no_subscriptions_sends_nothing(harness):
    client, _, opened = harness([])
    await client.connect()
    await client.resubscribe()
    assert opened[0][0].sent == []


async def test_client_listens_for_account_switches(monkeypatch):
    from capital_cli.core.session import get_session_manager, reset_session_manager

    reset_session_manager()
    try:
        client = WebSocketClient()
        assert client.resubscribe in get_session_manager()._account_switch_listeners
    finally:
        reset_session_manager()


async def test_a_real_account_switch_puts_subscribe_frames_on_the_socket(harness, monkeypatch):
    from capital_cli.core.session import SessionManager
    from tests.test_session_account_reapply import _Client

    client, _, opened = harness([])
    manager = SessionManager()
    manager.client = _Client()
    manager.add_account_switch_listener(client.resubscribe)
    await manager.login()
    await client.connect()
    await client.subscribe(["GOLD"])
    conn = opened[0][0]
    conn.sent.clear()

    await manager.switch_account("B")

    assert [m["payload"]["epics"] for m in _subscribes(conn)] == [["GOLD"]]
