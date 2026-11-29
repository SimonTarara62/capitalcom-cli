"""Tests locking StreamService to the same subscribe + stream behaviour the CLI had.

The service exposes async iterators of typed models (PriceTick / OHLCBar /
StreamAlert) and contains NO rendering. It must call ensure_logged_in, subscribe
with the same params, iterate the WebSocket stream, and respect the same
duration/stop semantics — without any Typer/Rich/output.
"""

from __future__ import annotations

from typing import Any

import pytest

from capital_cli.core.models import OHLCBar, PriceTick, StreamAlert
from capital_cli.services.streaming import StreamService


class _FakeWS:
    """Async context manager yielding canned ticks then stopping."""

    def __init__(self, ticks: list[PriceTick]) -> None:
        self._ticks = ticks
        self.subscribed: list[str] | None = None
        self.entered = False
        self.exited = False

    async def __aenter__(self) -> _FakeWS:
        self.entered = True
        return self

    async def __aexit__(self, *a: Any) -> None:
        self.exited = True

    async def subscribe(self, epics: list[str]) -> None:
        self.subscribed = epics

    async def stream(self, duration: float = 300.0):
        for t in self._ticks:
            yield t


class _FakeOHLCWS:
    def __init__(self, bars: list[OHLCBar]) -> None:
        self._bars = bars
        self.ohlc_sub: tuple[Any, ...] | None = None
        self.exited = False

    async def __aenter__(self) -> _FakeOHLCWS:
        return self

    async def __aexit__(self, *a: Any) -> None:
        self.exited = True

    async def subscribe_ohlc(
        self, epics: list[str], resolutions: list[str], bar_type: str = "classic"
    ) -> None:
        self.ohlc_sub = (epics, resolutions, bar_type)

    async def stream_ohlc(self, duration: float = 300.0):
        for b in self._bars:
            yield b


class _FakeSession:
    def __init__(self) -> None:
        self.logged_in = 0

    async def ensure_logged_in(self) -> None:
        self.logged_in += 1


@pytest.fixture
def wired(monkeypatch):
    def _wire(ws: Any):
        session = _FakeSession()
        monkeypatch.setattr(
            "capital_cli.services.streaming.get_session_manager", lambda: session
        )
        monkeypatch.setattr(
            "capital_cli.services.streaming.get_websocket_client", lambda: ws
        )
        return session

    return _wire


@pytest.mark.asyncio
async def test_prices_yields_typed_ticks(wired):
    ticks = [
        PriceTick(epic="GOLD", bid=2000.0, offer=2001.0, timestamp="2026-06-12T00:00:00Z"),
        PriceTick(epic="GOLD", bid=2002.0, offer=2003.0, timestamp="2026-06-12T00:00:01Z"),
    ]
    ws = _FakeWS(ticks)
    session = wired(ws)

    out = [t async for t in StreamService().prices(["GOLD"], duration=1.0)]

    assert len(out) == 2
    assert all(isinstance(t, PriceTick) for t in out)
    assert out[0].epic == "GOLD"
    assert ws.subscribed == ["GOLD"]
    assert ws.exited is True  # connection torn down via the context manager
    assert session.logged_in == 1


@pytest.mark.asyncio
async def test_candles_yields_typed_bars(wired):
    bars = [
        OHLCBar(
            epic="BTCUSD",
            resolution="MINUTE",
            type="classic",
            price_type="bid",
            timestamp="2026-06-13T00:00:00Z",
            open=1.0,
            high=2.0,
            low=0.5,
            close=1.5,
        )
    ]
    ws = _FakeOHLCWS(bars)
    wired(ws)

    out = [b async for b in StreamService().candles(["BTCUSD"], ["MINUTE"], duration=1.0)]

    assert len(out) == 1
    assert isinstance(out[0], OHLCBar)
    assert ws.ohlc_sub == (["BTCUSD"], ["MINUTE"], "classic")
    assert ws.exited is True


@pytest.mark.asyncio
async def test_alerts_yields_streamalert_on_crossing_and_stops(wired):
    ticks = [
        PriceTick(epic="GOLD", bid=1990.0, offer=1992.0, timestamp="2026-06-12T00:00:00Z"),
        PriceTick(epic="GOLD", bid=2010.0, offer=2012.0, timestamp="2026-06-12T00:00:01Z"),
        PriceTick(epic="GOLD", bid=2020.0, offer=2022.0, timestamp="2026-06-12T00:00:02Z"),
    ]
    ws = _FakeWS(ticks)
    wired(ws)

    out = [
        a
        async for a in StreamService().alerts(
            "GOLD", 2000.0, direction="ABOVE", auto_close=True, duration=1.0
        )
    ]

    assert len(out) == 1  # auto_close stops after the first trigger
    assert isinstance(out[0], StreamAlert)
    assert out[0].condition == "LEVEL_ABOVE"
    assert out[0].epic == "GOLD"
    assert ws.subscribed == ["GOLD"]


@pytest.mark.asyncio
async def test_alerts_keep_open_yields_all_crossings(wired):
    ticks = [
        PriceTick(epic="GOLD", bid=2010.0, offer=2012.0, timestamp="2026-06-12T00:00:01Z"),
        PriceTick(epic="GOLD", bid=2020.0, offer=2022.0, timestamp="2026-06-12T00:00:02Z"),
    ]
    ws = _FakeWS(ticks)
    wired(ws)

    out = [
        a
        async for a in StreamService().alerts(
            "GOLD", 2000.0, direction="ABOVE", auto_close=False, duration=1.0
        )
    ]

    assert len(out) == 2


# ---------------------------------------------------------------------------
# STREAMING_DISABLED and portfolio_snapshots
# ---------------------------------------------------------------------------

_DISABLED_MSG = "WebSocket streaming is disabled. Set CAP_WS_ENABLED=true to enable."
_ROW_KEYS = {
    "deal_id",
    "epic",
    "direction",
    "size",
    "open_level",
    "current_price",
    "pnl",
    "currency",
}


def _enable_ws(monkeypatch) -> None:
    from capital_cli.core.config import reset_config

    monkeypatch.setenv("CAP_WS_ENABLED", "true")
    reset_config()


def _pos(deal, epic, direction, size, level, upl, bid, offer):
    return {
        "position": {
            "dealId": deal,
            "direction": direction,
            "size": size,
            "level": level,
            "upl": upl,
            "currency": "USD",
        },
        "market": {"epic": epic, "bid": bid, "offer": offer},
    }


@pytest.mark.asyncio
async def test_connect_disabled_has_streaming_disabled_code():
    from capital_cli.core.errors import SessionError
    from capital_cli.core.websocket_client import WebSocketClient

    with pytest.raises(SessionError) as exc:
        await WebSocketClient().connect()
    assert exc.value.code == "STREAMING_DISABLED"
    assert _DISABLED_MSG in str(exc.value)


@pytest.mark.asyncio
async def test_prices_surfaces_streaming_disabled(monkeypatch):
    from capital_cli.core.errors import SessionError
    from capital_cli.core.websocket_client import WebSocketClient

    monkeypatch.setattr(
        "capital_cli.services.streaming.get_session_manager", lambda: _FakeSession()
    )
    monkeypatch.setattr("capital_cli.services.streaming.get_websocket_client", WebSocketClient)
    with pytest.raises(SessionError) as exc:
        [t async for t in StreamService().prices(["GOLD"], duration=1.0)]
    assert exc.value.code == "STREAMING_DISABLED"


class _SnapWS:
    """Fake client that lets a script run between ticks."""

    def __init__(self, ticks: list[PriceTick]) -> None:
        self._ticks = ticks
        self.subscribe_calls: list[list[str]] = []
        self.on_tick: list[Any] = []

    async def __aenter__(self) -> _SnapWS:
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def subscribe(self, epics: list[str]) -> None:
        self.subscribe_calls.append(list(epics))

    async def stream(self, duration: float = 300.0):
        for i, t in enumerate(self._ticks):
            if i < len(self.on_tick) and self.on_tick[i]:
                self.on_tick[i]()
            yield t


class _FakeTrading:
    def __init__(self, reads: list[list[dict[str, Any]]]) -> None:
        self.reads = reads
        self.calls = 0

    async def list_positions(self, **kw: Any) -> dict[str, Any]:
        data = self.reads[min(self.calls, len(self.reads) - 1)]
        self.calls += 1
        return {"positions": data}


def _tick(epic, bid, offer, ts="2026-06-12T00:00:00Z"):
    return PriceTick(epic=epic, bid=bid, offer=offer, timestamp=ts)


@pytest.fixture
def snap_env(monkeypatch, wired):
    _enable_ws(monkeypatch)
    clock = {"t": 0.0}
    monkeypatch.setattr("capital_cli.services.streaming._monotonic", lambda: clock["t"])

    def _setup(ws, reads):
        wired(ws)
        trading = _FakeTrading(reads)
        monkeypatch.setattr("capital_cli.services.streaming.TradingService", lambda: trading)
        return trading

    return clock, _setup


@pytest.mark.asyncio
async def test_portfolio_snapshots_disabled_raises_before_http(monkeypatch):
    from capital_cli.core.errors import SessionError

    called = []

    class _T:
        async def list_positions(self, **kw):
            called.append(1)
            return {"positions": []}

    monkeypatch.setattr("capital_cli.services.streaming.TradingService", _T)
    with pytest.raises(SessionError) as exc:
        [s async for s in StreamService().portfolio_snapshots(duration=1.0)]
    assert exc.value.code == "STREAMING_DISABLED"
    assert called == []


@pytest.mark.asyncio
async def test_portfolio_snapshots_no_positions_never_connects(snap_env):
    _, setup = snap_env

    class _Boom(_SnapWS):
        async def __aenter__(self):
            raise AssertionError("must not connect")

    setup(_Boom([]), [[]])
    out = [s async for s in StreamService().portfolio_snapshots(duration=1.0)]
    assert out == []


@pytest.mark.asyncio
async def test_portfolio_snapshots_prices_pnl_and_throttle(snap_env):
    clock, setup = snap_env
    first = [
        _pos("d1", "ETHUSD", "BUY", 2, 3000.0, 5.0, 3010.0, 3011.0),
        _pos("d2", "BTCUSD", "SELL", 1, 60000.0, -2.0, 60100.0, 60110.0),
    ]
    later = [
        _pos("d1", "ETHUSD", "BUY", 2, 3000.0, 7.5, 3020.0, 3021.0),
        _pos("d2", "BTCUSD", "SELL", 1, 60000.0, -1.5, 60090.0, 60095.0),
    ]
    ws = _SnapWS(
        [
            _tick("ETHUSD", 3020.0, 3021.0),  # throttled (t=0)
            _tick("BTCUSD", 60090.0, 60095.0),  # throttled (t=0)
            _tick("ETHUSD", 3025.0, 3026.0),  # after interval
        ]
    )
    ws.on_tick = [None, None, lambda: clock.update(t=6.0)]
    trading = setup(ws, [first, later])

    out = [s async for s in StreamService().portfolio_snapshots(duration=1.0, interval=5.0)]

    assert len(out) == 2
    assert ws.subscribe_calls == [["ETHUSD", "BTCUSD"]]
    s0, s1 = out
    by0 = {r["epic"]: r for r in s0.positions}
    assert by0["ETHUSD"]["current_price"] == 3010.0  # market bid of the read
    assert by0["BTCUSD"]["current_price"] == 60110.0  # market offer of the read
    assert s0.total_pnl == 3.0
    by1 = {r["epic"]: r for r in s1.positions}
    assert by1["ETHUSD"]["current_price"] == 3025.0  # tick bid for BUY
    assert by1["BTCUSD"]["current_price"] == 60095.0  # tick offer for SELL
    assert by1["ETHUSD"]["pnl"] == 7.5
    assert s1.total_pnl == 6.0
    for r in s1.positions:
        assert set(r) == _ROW_KEYS
    assert by1["ETHUSD"]["deal_id"] == "d1"
    assert by1["ETHUSD"]["open_level"] == 3000.0
    assert by1["ETHUSD"]["currency"] == "USD"
    assert s1.timestamp.endswith("Z")
    assert trading.calls == 2


@pytest.mark.asyncio
async def test_portfolio_snapshots_new_and_closed_positions(snap_env):
    clock, setup = snap_env
    eth = _pos("d1", "ETHUSD", "BUY", 1, 3000.0, 1.0, 3010.0, 3011.0)
    btc = _pos("d2", "BTCUSD", "SELL", 1, 60000.0, 2.0, 60100.0, 60110.0)
    gold = _pos("d3", "GOLD", "BUY", 1, 2000.0, 3.0, 2001.0, 2002.0)
    ws = _SnapWS([_tick("ETHUSD", 3012.0, 3013.0), _tick("ETHUSD", 3014.0, 3015.0)])
    ws.on_tick = [lambda: clock.update(t=10.0), lambda: clock.update(t=20.0)]
    setup(ws, [[eth, btc], [eth, gold], [gold]])

    out = [s async for s in StreamService().portfolio_snapshots(duration=1.0, interval=5.0)]

    assert [sorted(r["epic"] for r in s.positions) for s in out] == [
        ["BTCUSD", "ETHUSD"],
        ["ETHUSD", "GOLD"],
        ["GOLD"],
    ]
    assert ws.subscribe_calls == [["ETHUSD", "BTCUSD"], ["GOLD"]]


@pytest.mark.asyncio
async def test_portfolio_snapshots_empty_after_all_closed(snap_env):
    clock, setup = snap_env
    eth = _pos("d1", "ETHUSD", "BUY", 1, 3000.0, 1.0, 3010.0, 3011.0)
    ws = _SnapWS([_tick("ETHUSD", 3012.0, 3013.0)])
    ws.on_tick = [lambda: clock.update(t=10.0)]
    setup(ws, [[eth], []])

    out = [s async for s in StreamService().portfolio_snapshots(duration=1.0, interval=5.0)]

    assert len(out) == 2
    assert out[1].positions == []
    assert out[1].total_pnl == 0.0
