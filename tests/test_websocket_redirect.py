"""The streaming connection does not follow a redirect.

Its handshake carries the session tokens, and the library would follow a redirect to
another host with them. Two real servers on this machine; nothing leaves it.
"""

from __future__ import annotations

from typing import Any

import pytest
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from capital_cli.core.errors import ErrorCode, UpstreamError
from capital_cli.core.models import SessionTokens
from capital_cli.core.websocket_client import WebSocketClient


class _LoggedIn:
    def __init__(self) -> None:
        tokens = SessionTokens(cst="cst-secret", x_security_token="sec-secret")
        self.client = type("C", (), {"session_tokens": tokens})()

    async def ensure_logged_in(self, *, force: bool = False) -> None:
        return None

    def get_status(self) -> Any:
        return type("S", (), {"logged_in": True})()

    def add_account_switch_listener(self, _listener: Any) -> None:
        return None


async def _stay_open(connection: Any) -> None:
    await connection.wait_closed()


def _client(port: int) -> WebSocketClient:
    client = WebSocketClient()
    client.session_manager = _LoggedIn()  # type: ignore[assignment]
    client.config = type("Cfg", (), {"cap_ws_enabled": True, "ws_url": f"ws://127.0.0.1:{port}/"})()
    return client


def _port(server: Any) -> int:
    return server.sockets[0].getsockname()[1]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_streaming_does_not_follow_a_redirect(status):
    asked: list[Any] = []
    elsewhere_saw: list[Any] = []

    def elsewhere_request(_connection: Any, request: Any) -> None:
        elsewhere_saw.append(request.headers)

    async with serve(_stay_open, "127.0.0.1", 0, process_request=elsewhere_request) as elsewhere:
        target = f"ws://localhost:{_port(elsewhere)}/taken"

        def redirect(_connection: Any, request: Any) -> Response:
            asked.append(request.headers)
            return Response(status, "Redirect", Headers({"Location": target}))

        async with serve(_stay_open, "127.0.0.1", 0, process_request=redirect) as server:
            client = _client(_port(server))
            with pytest.raises(UpstreamError) as exc:
                await client.connect()

    assert exc.value.code == ErrorCode.UPSTREAM_ERROR
    assert str(status) in exc.value.message and "not followed" in exc.value.message
    assert exc.value.details["status_code"] == status
    assert len(asked) == 1 and asked[0]["CST"] == "cst-secret"  # the configured host only
    assert elsewhere_saw == []
    assert "secret" not in exc.value.message and "taken" not in exc.value.message


async def test_streaming_still_connects_where_no_redirect_is_answered():
    async with serve(_stay_open, "127.0.0.1", 0) as server:
        client = _client(_port(server))
        await client.connect()
        assert client._ws is not None
        await client.close()
