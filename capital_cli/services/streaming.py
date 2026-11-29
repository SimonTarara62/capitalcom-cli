"""StreamService — presentation-free async iterators over the WebSocket stream.

Each method moves the ensure_logged_in + subscribe + parse/yield logic out of
``cli/stream_cmds.py``. It yields typed core models (PriceTick / OHLCBar /
StreamAlert) and contains NO rendering: no Typer, Rich, or ``out``. The CLI keeps
the NDJSON / Rich ``Live`` loop and just consumes these iterators; the SDK can
consume them too.

The WebSocket lifecycle is preserved exactly as the CLI had it: each generator
opens the client with ``async with ws:`` so the connection is connected on entry
and closed/unsubscribed on exit — including when the consumer stops iterating
early (e.g. ``alerts`` auto-close) or an exception propagates, because exiting
the ``async for`` body triggers the generator's ``aclose()`` which unwinds the
``async with``.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

from capital_cli.core.config import get_config
from capital_cli.core.errors import ErrorCode, SessionError
from capital_cli.core.models import OHLCBar, PortfolioSnapshot, PriceTick, StreamAlert
from capital_cli.core.session import get_session_manager
from capital_cli.core.websocket_client import get_websocket_client
from capital_cli.services.trading import TradingService

_MAX_EPICS = 40


def _monotonic() -> float:
    """Clock used for the snapshot interval throttle (patched in tests)."""
    return time.monotonic()


def _to_float(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _snapshot_rows(
    raw_positions: list[dict[str, Any]], latest: dict[str, PriceTick]
) -> list[dict[str, Any]]:
    """Flatten broker positions into snapshot rows with price and P&L."""
    rows: list[dict[str, Any]] = []
    for item in raw_positions:
        pos = item.get("position", {}) or {}
        market = item.get("market", {}) or {}
        epic = market.get("epic")
        if not epic:
            continue
        direction = pos.get("direction")
        side = "bid" if direction == "BUY" else "offer"
        tick = latest.get(epic)
        price = getattr(tick, side) if tick is not None else _to_float(market.get(side))
        rows.append(
            {
                "deal_id": pos.get("dealId"),
                "epic": epic,
                "direction": direction,
                "size": _to_float(pos.get("size")) or 0.0,
                "open_level": _to_float(pos.get("level")) or 0.0,
                "current_price": price,
                "pnl": _to_float(pos.get("upl")),
                "currency": pos.get("currency"),
            }
        )
    return rows


def _make_snapshot(rows: list[dict[str, Any]]) -> PortfolioSnapshot:
    return PortfolioSnapshot(
        positions=rows,
        total_pnl=sum(r["pnl"] for r in rows if r["pnl"] is not None),
        timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
    )


class StreamService:
    """Async-iterator streaming domain service."""

    async def prices(
        self, epics: list[str], *, duration: float = 300.0
    ) -> AsyncIterator[PriceTick]:
        """Subscribe to and yield live price ticks for ``epics`` until ``duration``."""
        await get_session_manager().ensure_logged_in()
        ws = get_websocket_client()
        async with ws:
            await ws.subscribe(epics)
            async for tick in ws.stream(duration=duration):
                yield tick

    async def candles(
        self,
        epics: list[str],
        resolutions: list[str],
        *,
        bar_type: str = "classic",
        duration: float = 300.0,
    ) -> AsyncIterator[OHLCBar]:
        """Subscribe to and yield live OHLC bars until ``duration``."""
        await get_session_manager().ensure_logged_in()
        ws = get_websocket_client()
        async with ws:
            await ws.subscribe_ohlc(epics, resolutions, bar_type)
            async for bar in ws.stream_ohlc(duration=duration):
                yield bar

    async def portfolio(
        self, epics: list[str], *, duration: float = 300.0
    ) -> AsyncIterator[PriceTick]:
        """Subscribe to and yield live price ticks for the given position EPICs.

        The CLI resolves open-position EPICs via HTTP and aggregates ticks into
        portfolio snapshots; this iterator only handles the subscribe + stream
        half so the snapshot/throttle/render logic can stay in the CLI byte-for-
        byte.
        """
        await get_session_manager().ensure_logged_in()
        ws = get_websocket_client()
        async with ws:
            await ws.subscribe(epics)
            async for tick in ws.stream(duration=duration):
                yield tick

    async def portfolio_snapshots(
        self, *, duration: float = 300.0, interval: float = 5.0
    ) -> AsyncIterator[PortfolioSnapshot]:
        """Yield portfolio snapshots (price and P&L per open position).

        The first snapshot is yielded immediately; later ones at most once per
        ``interval`` seconds as ticks arrive. Each snapshot re-reads the open
        positions so P&L is the broker's own figure and opened/closed positions
        appear/disappear. Ends at once when there are no open positions.
        """
        if not get_config().cap_ws_enabled:
            raise SessionError(
                "WebSocket streaming is disabled. Set CAP_WS_ENABLED=true to enable.",
                code=ErrorCode.STREAMING_DISABLED,
            )
        trading = TradingService()
        raw = (await trading.list_positions()).get("positions", [])
        if not _snapshot_rows(raw, {}):
            return
        await get_session_manager().ensure_logged_in()
        ws = get_websocket_client()
        latest: dict[str, PriceTick] = {}
        subscribed: list[str] = []

        async def _sync_subscriptions(rows: list[dict[str, Any]]) -> None:
            new = [
                e
                for e in dict.fromkeys(r["epic"] for r in rows)
                if e not in subscribed and len(subscribed) < _MAX_EPICS
            ]
            if new:
                new = new[: _MAX_EPICS - len(subscribed)]
                await ws.subscribe(new)
                subscribed.extend(new)

        async with ws:
            rows = _snapshot_rows(raw, latest)
            await _sync_subscriptions(rows)
            yield _make_snapshot(rows)
            last_emit = _monotonic()
            async for tick in ws.stream(duration=duration):
                latest[tick.epic] = tick
                if _monotonic() - last_emit < interval:
                    continue
                raw = (await trading.list_positions()).get("positions", [])
                rows = _snapshot_rows(raw, latest)
                await _sync_subscriptions(rows)
                yield _make_snapshot(rows)
                last_emit = _monotonic()

    async def alerts(
        self,
        epic: str,
        level: float,
        *,
        direction: str = "ABOVE",
        auto_close: bool = True,
        duration: float = 300.0,
    ) -> AsyncIterator[StreamAlert]:
        """Yield a StreamAlert each time ``epic``'s mid crosses ``level``.

        Stops after the first crossing when ``auto_close`` is set. ``direction``
        must already be normalised to ``ABOVE`` or ``BELOW`` by the caller.
        """
        await get_session_manager().ensure_logged_in()
        ws = get_websocket_client()
        async with ws:
            await ws.subscribe([epic])
            async for tick in ws.stream(duration=duration):
                mid = (tick.bid + tick.offer) / 2
                hit = (direction == "ABOVE" and mid >= level) or (
                    direction == "BELOW" and mid <= level
                )
                if hit:
                    yield StreamAlert(
                        epic=tick.epic,
                        condition=f"LEVEL_{direction}",
                        trigger_price=level,
                        current_price=mid,
                        timestamp=tick.timestamp,
                    )
                    if auto_close:
                        break
