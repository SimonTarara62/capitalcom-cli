"""SDK e2e for the behaviour changed in 0.8.1, against the real demo API.

    CAPCTL_E2E=1 pytest tests/e2e/test_sdk_release_0_8_1_e2e.py -m e2e -v

Each run costs about five logins of the API key's budget (20 per 5 minutes,
shared by everything that uses the key).

Nothing here places, amends or cancels an order. The only things created are
watchlists named ``e2e081-*``, deleted again in ``finally``. A session
is "ended on the broker side" by sending DELETE /session with its tokens from a
separate HTTP client, so the SDK still believes the session is valid.
conftest._use_real_env points config at the real .env and a private state file.
"""

import asyncio
import contextlib
import os
import time

import httpx
import pytest

pytestmark = pytest.mark.e2e
if not os.environ.get("CAPCTL_E2E"):
    pytest.skip("set CAPCTL_E2E=1", allow_module_level=True)

PREFIX = "e2e081-"  # the broker limits watchlist names to 20 characters


async def _end_session_on_broker_side(app) -> str:
    """Log the SDK's current session out behind its back; return the dead CST."""
    tokens = app.session.tokens
    assert tokens is not None
    async with httpx.AsyncClient(base_url=app.config.api_base_url, timeout=20) as raw:
        resp = await raw.delete(
            "/session",
            headers={
                "X-CAP-API-KEY": app.config.cap_api_key,
                "CST": tokens.cst,
                "X-SECURITY-TOKEN": tokens.x_security_token,
            },
        )
    assert resp.status_code == 200, resp.status_code
    await asyncio.sleep(1.2)  # logins: 1 per second per API key
    return tokens.cst


async def _broker_account(app) -> str:
    return (await app.session.details())["accountId"]


async def _create_and_check_watchlist(app, name: str) -> None:
    """POST /watchlists, then make sure exactly one list of that name exists."""
    created_id = None
    try:
        created = await app.watchlists.create(name, confirm=True)
        created_id = created.get("watchlistId")
        assert created_id, created
        lists = (await app.watchlists.list()).get("watchlists", [])
        assert [w["id"] for w in lists if w.get("name") == name] == [created_id]
    finally:
        if created_id:
            await app.watchlists.delete(created_id, confirm=True)


def test_non_get_request_is_retried_after_the_session_ended():
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            account_before = await _broker_account(app)
            dead_cst = await _end_session_on_broker_side(app)

            await _create_and_check_watchlist(app, f"{PREFIX}{int(time.time()) % 1_000_000}")

            assert app.session.tokens.cst != dead_cst  # a new session was started
            assert await _broker_account(app) == account_before

    asyncio.run(_run())


def test_non_get_retry_returns_to_the_selected_account():
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            default_account = await _broker_account(app)
            accounts = (await app.accounts.list()).get("accounts", [])
            others = [a["accountId"] for a in accounts if a["accountId"] != default_account]
            if not others:
                pytest.skip("the demo login has only one account")
            selected = others[0]
            try:
                await app.session.switch_account(selected)
                assert await _broker_account(app) == selected
                dead_cst = await _end_session_on_broker_side(app)

                await _create_and_check_watchlist(app, f"{PREFIX}s{int(time.time()) % 1_000_000}")

                assert app.session.tokens.cst != dead_cst
                # A new session starts on the default account; the retry must
                # have run on the selected one.
                assert await _broker_account(app) == selected
            finally:
                await app.session.logout()  # drops the selection (private state file)

    asyncio.run(_run())


def test_more_than_50_epics_and_market_ids_are_split():
    from capital_cli.core.errors import UpstreamError
    from capital_cli.core.http_client import get_client
    from capital_cli.sdk import CapitalComApp

    async def _run():
        async with CapitalComApp() as app:
            node = await app.markets.navigation_node("hierarchy_v1.commons.most_traded", limit=500)
            epics = list(dict.fromkeys(m["epic"] for m in node.get("markets", [])))[:120]
            if len(epics) < 51:
                pytest.skip(f"only {len(epics)} markets found")

            # The broker itself refuses more than 50 in one request.
            for path, key in (("/markets", "epics"), ("/clientsentiment", "marketIds")):
                with pytest.raises(UpstreamError) as exc:
                    await get_client().get(path, params={key: ",".join(epics[:51])})
                assert "error.too-many.epics" in exc.value.message

            found = await app.markets.search(None, epics=",".join(epics), limit=500)
            got = [d["instrument"]["epic"] for d in found["marketDetails"]]
            assert sorted(got) == sorted(epics)

            sentiments = (await app.markets.sentiment(epics))["clientSentiments"]
            assert sorted(s["marketId"] for s in sentiments) == sorted(epics)

    asyncio.run(_run())


def test_stream_logs_in_again_when_the_session_is_revoked():
    from capital_cli.core import websocket_client as ws_mod
    from capital_cli.sdk import CapitalComApp

    async def _run():
        ws_mod._websocket_client = None  # bind the stream client to this app's session
        try:
            async with CapitalComApp() as app:
                if not app.config.cap_ws_enabled:
                    pytest.skip("CAP_WS_ENABLED is not true")
                await _broker_account(app)  # a GET: renews a cached session that has ended
                dead_cst = None
                ticks_after = 0
                async with contextlib.aclosing(
                    app.stream.prices(["BTCUSD"], duration=45)
                ) as ticks:
                    async for _tick in ticks:
                        if dead_cst is None:
                            dead_cst = await _end_session_on_broker_side(app)
                        elif app.session.tokens and app.session.tokens.cst != dead_cst:
                            ticks_after += 1
                            if ticks_after >= 3:
                                break
                assert dead_cst is not None, "no tick arrived before the session was ended"
                assert ticks_after >= 3, "the stream did not resume on a new session"
        finally:
            ws_mod._websocket_client = None

    asyncio.run(_run())


def test_unknown_api_key_is_reported_with_the_broker_code():
    from capital_cli.core.errors import ErrorCode, SessionError
    from tests.e2e._helpers import sdk_app

    async def _run(app):
        with pytest.raises(SessionError) as exc:
            await app.session.login(force=True)
        assert exc.value.code == ErrorCode.AUTH_FAILED
        assert exc.value.details["broker_error_code"] == "error.invalid.api.key"
        assert "error.invalid.api.key" in exc.value.message
        assert "up to a minute" in exc.value.message

    overrides = {"CAP_API_KEY": "capctl-e2e-unknown-key", "CAP_PERSIST_SESSION": "false"}
    with sdk_app(overrides) as app:
        asyncio.run(_run(app))
