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
