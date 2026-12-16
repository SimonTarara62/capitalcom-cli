"""Every identifier a caller gives is encoded in the path, or refused before anything is sent.

Real services, client, session and risk engine. The requests go through httpx itself, so
the paths checked here are the ones a server would receive.
"""

from __future__ import annotations

import importlib
import inspect
import json
import pkgutil
from urllib.parse import quote

import httpx
import pytest

from capital_cli import services
from capital_cli.core import session as session_mod
from capital_cli.core.errors import CapitalCLIError, ErrorCode
from capital_cli.core.models import (
    Direction,
    PreviewPositionRequest,
    PreviewResult,
    PreviewWorkingOrderRequest,
    WorkingOrderType,
)
from capital_cli.services import confirmations, markets, trading, watchlists
from tests.test_session_account_reapply import _env

M, T, W = markets.MarketService, trading.TradingService, watchlists.WatchlistService
BASE = "/api/v1"


def _position(epic: str) -> PreviewPositionRequest:
    return PreviewPositionRequest(epic=epic, direction=Direction.BUY, size=1)


def _order(epic: str) -> PreviewWorkingOrderRequest:
    return PreviewWorkingOrderRequest(
        epic=epic, direction=Direction.BUY, size=1, type=WorkingOrderType.LIMIT, level=1
    )


def _confirmed(**options):
    return {"confirm": True, "wait": False, **options}


# (method, parameter) -> the call with the identifier, and the requests it makes.
CALLS = {
    ("MarketService.get", "epic"): (lambda v: M().get(v), ["GET /markets/{}"]),
    ("MarketService.prices", "epic"): (
        lambda v: M().prices(v),
        ["GET /prices/{}?resolution=MINUTE_15&max=200"],
    ),
    ("MarketService.sentiment", "market_ids"): (
        lambda v: M().sentiment([v]),
        ["GET /clientsentiment/{}"],
    ),
    ("MarketService.navigation_node", "node_id"): (
        lambda v: M().navigation_node(v),
        ["GET /marketnavigation/{}"],
    ),
    ("WatchlistService.get", "watchlist_id"): (lambda v: W().get(v), ["GET /watchlists/{}"]),
    ("WatchlistService.add_market", "watchlist_id"): (
        lambda v: W().add_market(v, "GOLD", confirm=True),
        ["PUT /watchlists/{}"],
    ),
    ("WatchlistService.remove_market", "watchlist_id"): (
        lambda v: W().remove_market(v, "GOLD", confirm=True),
        ["DELETE /watchlists/{}/GOLD"],
    ),
    ("WatchlistService.remove_market", "epic"): (
        lambda v: W().remove_market("12", v, confirm=True),
        ["DELETE /watchlists/12/{}"],
    ),
    ("WatchlistService.delete", "watchlist_id"): (
        lambda v: W().delete(v, confirm=True),
        ["DELETE /watchlists/{}"],
    ),
    ("TradingService.get_position", "deal_id"): (
        lambda v: T().get_position(v),
        ["GET /positions/{}"],
    ),
    ("TradingService.close_position", "deal_id"): (
        lambda v: T().close_position(v, **_confirmed()),
        ["DELETE /positions/{}"],
    ),
    ("TradingService.cancel_order", "deal_id"): (
        lambda v: T().cancel_order(v, **_confirmed()),
        ["DELETE /workingorders/{}"],
    ),
    ("TradingService.amend_position", "deal_id"): (
        lambda v: T().amend_position(v, **_confirmed(body={"stopLevel": 1})),
        ["GET /positions/{}", "PUT /positions/{}"],
    ),
    ("TradingService.amend_order", "deal_id"): (
        lambda v: T().amend_order(v, **_confirmed(body={"level": 1})),
        ["GET /workingorders", "PUT /workingorders/{}"],
    ),
    ("TradingService.preview_position", "epic"): (
        lambda v: T().preview_position(_position(v)),
        ["GET /markets/{}"],
    ),
    ("TradingService.preview_working_order", "epic"): (
        lambda v: T().preview_working_order(_order(v)),
        ["GET /markets/{}"],
    ),
    ("get_confirmation", "deal_reference"): (
        lambda v: confirmations.get_confirmation(v),
        ["GET /confirms/{}"],
    ),
    ("wait_for_confirmation", "deal_reference"): (
        lambda v: confirmations.wait_for_confirmation(v, timeout_s=5),
        ["GET /confirms/{}"],
    ),
}
# Text that goes into the query or the body of a request, or is looked up locally.
NOT_IN_A_PATH = {
    ("MarketService.search", "term"),
    ("MarketService.search", "epics"),
    ("MarketService.prices", "resolution"),
    ("MarketService.prices", "from_date"),
    ("MarketService.prices", "to_date"),
    ("WatchlistService.create", "name"),
    ("WatchlistService.add_market", "epic"),
    ("TradingService.execute_position", "preview_id"),
    ("TradingService.execute_working_order", "preview_id"),
    ("TradingService.amend_position", "body"),
    ("TradingService.amend_order", "body"),
    ("AccountService.set_preferences", "leverages"),
    ("AccountService.history_activity", "deal_id"),
    ("AccountService.history_transactions", "type_"),
    ("AccountService.history_activity", "from_date"),
    ("AccountService.history_activity", "to_date"),
    ("AccountService.history_transactions", "from_date"),
    ("AccountService.history_transactions", "to_date"),
}
each_call = pytest.mark.parametrize("call", CALLS, ids=lambda c: f"{c[0]}-{c[1]}")


def test_every_text_parameter_of_a_service_is_listed_here():
    """A new parameter belongs into CALLS, or into NOT_IN_A_PATH if it is in no path."""
    found = set()
    for info in pkgutil.iter_modules(services.__path__, f"{services.__name__}."):
        module = importlib.import_module(info.name)
        members = [
            (name, f) for name, f in vars(module).items() if inspect.iscoroutinefunction(f)
        ] + [
            (f"{cls.__name__}.{name}", f)
            for cls in vars(module).values()
            if inspect.isclass(cls) and cls.__module__ == module.__name__
            for name, f in vars(cls).items()
            if inspect.iscoroutinefunction(f) or inspect.isasyncgenfunction(f)
        ]
        for name, function in members:
            if name.split(".")[-1].startswith("_") or name.startswith("StreamService."):
                continue  # private, or sent as a WebSocket message that has no path
            for parameter in inspect.signature(function).parameters.values():
                if "str" in str(parameter.annotation).replace("[str, Any]", "str"):
                    found.add((name, parameter.name))
    listed = {call for call in CALLS if not call[0].startswith("TradingService.preview_")}
    assert found == listed | NOT_IN_A_PATH


class _Server:
    """Answers every request and keeps the request lines as they arrived."""

    def __init__(self) -> None:
        self.arrived: list[str] = []
        self.order_id = "D1"
        self.reference: object = "ref"

    def handle(self, request: httpx.Request) -> httpx.Response:
        line = f"{request.method} {request.url.raw_path.decode('ascii').removeprefix(BASE)}"
        self.arrived.append(line)
        if line == "POST /session":
            return httpx.Response(
                200,
                json={"currentAccountId": "A"},
                headers={"CST": "c", "X-SECURITY-TOKEN": "x"},
            )
        if line == "GET /positions":
            return httpx.Response(200, json={"positions": []})
        answer = {
            "dealReference": self.reference,
            "dealStatus": "ACCEPTED",
            "position": {"dealId": "D1", "direction": "BUY", "size": 1},
            "workingOrders": [{"workingOrderData": {"dealId": self.order_id}}],
        }
        return httpx.Response(200, content=json.dumps(answer))


@pytest.fixture
def server(monkeypatch, tmp_path):
    """Not logged in; trading is on for this in-memory config only."""
    from capital_cli.core.config import get_config
    from capital_cli.core.http_client import get_client
    from capital_cli.core.rate_limit import reset_rate_limiter
    from capital_cli.core.risk import reset_risk_engine

    _env(monkeypatch, tmp_path)
    config = get_config()
    assert config.cap_env.value == "demo"
    config.cap_allow_trading = True
    config.cap_allowed_epics = "ALL"
    reset_rate_limiter()
    reset_risk_engine()
    client, server = get_client(), _Server()

    async def handle(transport, request: httpx.Request) -> httpx.Response:
        return server.handle(request)

    # Below every client, so a command that makes its own one stays offline as well.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)

    async def unlimited(timeout=None):
        return True

    for name in ("acquire_global", "acquire_trading", "acquire_session"):
        monkeypatch.setattr(client.rate_limiter, name, unlimited)
    yield server
    session_mod.reset_session_manager()
    reset_risk_engine()


def _orders_counted() -> int:
    from capital_cli.core.risk import get_risk_engine, order_day

    return get_risk_engine().state.get_order_count(order_day())


@each_call
@pytest.mark.parametrize(
    "value",
    ["", " ", ".", "..", "../other/D1", "D1/../D2", "D1/D2", "..\\other\\D1", "D1%2FD2", "D1\n"],
)
async def test_a_value_that_is_no_identifier_is_refused_before_anything_is_sent(
    server, call, value
):
    with pytest.raises(CapitalCLIError) as exc:
        await CALLS[call][0](value)
    assert exc.value.code == ErrorCode.INVALID_REQUEST
    assert exc.value.message.startswith(f"{call[1]} ")
    assert server.arrived == []
    assert _orders_counted() == 0


@each_call
@pytest.mark.parametrize("value", ["D1", "EUR.USD_W-1", "...", "D1?x=1", "D1#x", "D 1", "D&1;x=2"])
async def test_special_characters_are_encoded_in_every_path(server, call, value):
    server.order_id = value
    make, requests = CALLS[call]
    await make(value)
    expected = [line.replace("{}", quote(value, safe="")) for line in requests]
    assert [line for line in server.arrived if line != "POST /session"] == expected


@pytest.mark.parametrize("reference", ["D1/D2", 12])
async def test_a_reference_that_cannot_be_read_does_not_hide_the_order(server, reference):
    """The order was sent, so this is an unknown outcome and not a refused request."""
    from capital_cli.core.risk import get_risk_engine

    server.reference = reference
    preview = PreviewResult(
        normalized_request={"epic": "GOLD", "direction": "BUY", "size": 1.0},
        checks=[],
        all_checks_passed=True,
        account_id="A",
    )
    get_risk_engine().state.save_preview(preview)
    result = await T().execute_position(preview.preview_id, confirm=True)
    assert result["dealReference"] == reference
    assert result["confirmation"]["status"] == "TIMEOUT"
    assert result["confirmation"]["error"]["code"] == ErrorCode.INVALID_REQUEST
    assert "was sent" in result["confirmation"]["message"]
    assert server.arrived == ["POST /session", "GET /positions", "POST /positions"]
    assert _orders_counted() == 1


COMMANDS = [
    "market get {}",
    "market prices {}",
    "market sentiment {}",
    "market nav-node {}",
    "trade position {}",
    "trade confirm {}",
    "trade confirm {} --wait",
    "trade preview-position {} BUY 1",
    "trade preview-order {} BUY LIMIT 1 1",
    "trade close {} --yes",
    "trade cancel {} --yes",
    "trade amend-position {} --stop-level 1 --yes",
    "trade amend-order {} --level 1 --yes",
    "watchlist get {}",
    "watchlist add {} GOLD --yes",
    "watchlist remove {} GOLD --yes",
    "watchlist remove 12 {} --yes",
    "watchlist delete {} --yes",
]


@pytest.mark.parametrize(
    "command, value",
    [(command, "A/B") for command in COMMANDS]
    # The command itself refuses an empty list of market IDs, with another message.
    + [(command, "") for command in COMMANDS if command != "market sentiment {}"],
)
def test_a_command_refuses_the_value_before_anything_is_sent(
    server, runner, tmp_path, command, value
):
    from capital_cli.cli.app import app

    arguments = [value if part == "{}" else part for part in command.split()]
    result = runner.invoke(app, ["--json", *arguments])
    assert result.exit_code == 2
    error = json.loads(result.stderr)["error"]
    assert error["code"] == ErrorCode.INVALID_REQUEST
    assert "must not" in error["message"]
    assert server.arrived == []
    assert not (tmp_path / "state.json").exists()
