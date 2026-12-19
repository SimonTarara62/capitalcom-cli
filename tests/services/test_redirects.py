"""A redirect is no success: nothing is reported as done, and an order stays an open question.

Real services, client, session, risk engine and state file; the requests go through httpx
itself, which must not follow the redirect either.
"""
# ruff: noqa: F811 - pytest fixtures imported from the module that owns the server

from __future__ import annotations

import json

import httpx
import pytest

from capital_cli.core.errors import ErrorCode, PreviewError, UpstreamError
from capital_cli.core.models import PreviewResult
from capital_cli.core.risk import get_risk_engine
from tests.services.test_identifiers import (
    BASE,
    T,
    W,
    _orders_counted,
    server,  # noqa: F401
)

ELSEWHERE = "https://elsewhere.example/login"


@pytest.fixture
def redirecting(server):
    """Every request but the login is answered with a redirect to another host.

    With ``reads_work``, only the requests that change something are.
    """
    plain = server.handle
    server.reads_work = False

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.host != "elsewhere.example", "the redirect was followed"
        if request.method == "POST" and request.url.path == f"{BASE}/session":
            return plain(request)
        if request.method == "GET" and server.reads_work:
            return plain(request)
        path = request.url.raw_path.decode("ascii").removeprefix(BASE)
        server.arrived.append(f"{request.method} {path}")
        return httpx.Response(302, headers={"Location": ELSEWHERE})

    server.handle = handle
    return server


def _sent(server) -> list[str]:
    return [line for line in server.arrived if line != "POST /session"]


async def test_a_redirected_watchlist_delete_is_not_reported_as_deleted(redirecting):
    with pytest.raises(UpstreamError) as exc:
        await W().delete("12", confirm=True)

    assert exc.value.details["status_code"] == 302
    assert _sent(redirecting) == ["DELETE /watchlists/12"]


async def test_a_redirected_removal_from_a_watchlist_is_not_reported_as_removed(redirecting):
    with pytest.raises(UpstreamError) as exc:
        await W().remove_market("12", "GOLD", confirm=True)

    assert exc.value.details["status_code"] == 302
    assert _sent(redirecting) == ["DELETE /watchlists/12/GOLD"]


async def test_a_redirected_read_is_an_error(redirecting):
    with pytest.raises(UpstreamError) as exc:
        await W().list()

    assert exc.value.details["status_code"] == 302
    assert "may have processed" not in exc.value.message
    assert _sent(redirecting) == ["GET /watchlists"]  # not sent again either


async def test_a_redirected_session_ping_is_not_reported_as_ok(redirecting):
    from capital_cli.core.session import get_session_manager

    session = get_session_manager()
    await session.ensure_logged_in()
    with pytest.raises(UpstreamError) as exc:
        await session.ping()

    assert exc.value.details["status_code"] == 302
    assert _sent(redirecting) == ["GET /ping"]


async def test_a_redirected_order_stays_claimed_and_counted(redirecting):
    """The broker did not refuse it, so the same preview must not send a second order."""
    preview = PreviewResult(
        normalized_request={"epic": "GOLD", "direction": "BUY", "size": 1.0},
        checks=[],
        all_checks_passed=True,
        account_id="A",
    )
    get_risk_engine().state.save_preview(preview)
    redirecting.reads_work = True

    with pytest.raises(UpstreamError) as exc:
        await T().execute_position(preview.preview_id, confirm=True)

    assert exc.value.details["status_code"] == 302
    assert "may have processed" in exc.value.message
    assert _orders_counted() == 1
    with pytest.raises(PreviewError) as again:
        await T().execute_position(preview.preview_id, confirm=True)
    assert again.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert _sent(redirecting).count("POST /positions") == 1


@pytest.mark.parametrize(
    "command",
    ["watchlist delete 12 --yes", "watchlist remove 12 GOLD --yes", "watchlist list"],
)
def test_a_command_reports_a_redirect_as_an_error(redirecting, runner, command):
    from capital_cli.cli.app import app

    result = runner.invoke(app, ["--json", *command.split()])

    assert result.exit_code == 7
    assert result.stdout == ""
    error = json.loads(result.stderr.splitlines()[-1])["error"]
    assert error["code"] == ErrorCode.UPSTREAM_ERROR
    assert "HTTP 302" in error["message"] and "elsewhere.example" in error["message"]
