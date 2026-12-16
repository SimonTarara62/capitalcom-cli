"""Tests locking TradingService to the same broker orchestration trade_cmds did.

Critical invariants (MOVE-NOT-REWRITE):
- Execution guards run INSIDE the service BEFORE any mutating HTTP call.
- execute-position fetches open positions and runs check_open_position_limit.
- Each mutation: guard -> [limit] -> preview -> build -> HTTP -> increment ->
  confirm -> audit, with identical kwargs. A blocked guard makes NO HTTP call,
  NO increment, and NO audit.
- Order executes claim the preview right before the POST and record the deal
  reference right after it: guard -> [limit] -> claim -> POST -> record ->
  increment. A blocked guard or limit makes NO claim.
- audit_mutation now lives in the service module (SDK consumers get auditing).
"""

from __future__ import annotations

from typing import Any

import pytest

from capital_cli.core.errors import (
    CapitalCLIError,
    ConfirmRequiredError,
    ErrorCode,
    RiskLimitError,
)
from capital_cli.services.trading import TradingService, merge_amend_body


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    def __init__(
        self,
        responses: dict[str, dict[str, Any]] | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self._responses = responses or {}
        # Shared with _FakeRisk so tests can assert the interleaved call order.
        self._events = events if events is not None else []

    def _resp(self, path: str) -> _FakeResp:
        return _FakeResp(self._responses.get(path, {}))

    async def get(self, path: str, **kw: Any) -> _FakeResp:
        self.calls.append(("GET", path, kw))
        self._events.append("GET")
        return self._resp(path)

    async def post(self, path: str, **kw: Any) -> _FakeResp:
        self.calls.append(("POST", path, kw))
        self._events.append("POST")
        return self._resp(path)

    async def delete(self, path: str, **kw: Any) -> _FakeResp:
        self.calls.append(("DELETE", path, kw))
        return self._resp(path)

    async def put(self, path: str, **kw: Any) -> _FakeResp:
        self.calls.append(("PUT", path, kw))
        return self._resp(path)


class _FakeSession:
    def __init__(self) -> None:
        self.logged_in = 0
        self.account_id = "ACC1"

    async def ensure_logged_in(self) -> None:
        self.logged_in += 1


class _FakePreview:
    account_id = None

    def __init__(self, normalized: dict[str, Any]) -> None:
        self.normalized_request = normalized


class _FakeRisk:
    def __init__(
        self,
        *,
        normalized: dict[str, Any] | None = None,
        guard_raises: Exception | None = None,
        limit_raises: Exception | None = None,
    ) -> None:
        self.guard_calls: list[dict[str, Any]] = []
        self.guard_accounts: list[str | None] = []
        self.limit_calls: list[int] = []
        self.increment_calls = 0
        self.events: list[str] = []
        self.claimed: list[str] = []
        self.released: list[str] = []
        self.recorded: list[tuple[str, str | None]] = []
        self._normalized = normalized or {"epic": "GOLD", "direction": "BUY", "size": 1.0}
        self._guard_raises = guard_raises
        self._limit_raises = limit_raises

    def validate_execution_guards(
        self, *, confirm: bool, preview_id: str | None = None, account_id: str | None = None
    ) -> None:
        self.guard_calls.append({"confirm": confirm, "preview_id": preview_id})
        self.guard_accounts.append(account_id)
        self.events.append("guard")
        if self._guard_raises is not None:
            raise self._guard_raises

    def check_open_position_limit(self, count: int) -> None:
        self.limit_calls.append(count)
        self.events.append("limit")
        if self._limit_raises is not None:
            raise self._limit_raises

    def get_preview(self, preview_id: str) -> _FakePreview:
        return _FakePreview(self._normalized)

    def claim_preview(self, preview_id: str) -> _FakePreview:
        self.claimed.append(preview_id)
        self.events.append("claim")
        return _FakePreview(self._normalized)

    def release_preview_claim(self, preview_id: str) -> None:
        self.released.append(preview_id)
        self.events.append("release")

    def record_preview_execution(self, preview_id: str, deal_reference: str | None) -> None:
        self.recorded.append((preview_id, deal_reference))
        self.events.append("record")

    def increment_order_count(self) -> None:
        self.increment_calls += 1
        self.events.append("increment")


class _FakeConfig:
    def __init__(self, env: str = "demo") -> None:
        self.cap_env = type("E", (), {"value": env})()


@pytest.fixture
def wired(monkeypatch):
    audited: list[dict[str, Any]] = []
    confirmed: list[tuple[str, float]] = []

    def _wire(
        *,
        responses: dict[str, dict[str, Any]] | None = None,
        risk: _FakeRisk | None = None,
        confirmation: dict[str, Any] | None = None,
    ):
        risk = risk if risk is not None else _FakeRisk()
        client = _FakeClient(responses, events=risk.events)
        session = _FakeSession()
        config = _FakeConfig()

        async def fake_wait(deal_reference: str, timeout_s: float, **kw: Any) -> dict[str, Any]:
            confirmed.append((deal_reference, timeout_s))
            return confirmation if confirmation is not None else {"status": "ACCEPTED"}

        def fake_audit(**kwargs: Any) -> None:
            audited.append(kwargs)

        monkeypatch.setattr("capital_cli.services.trading.get_client", lambda: client)
        monkeypatch.setattr("capital_cli.services.trading.get_session_manager", lambda: session)
        monkeypatch.setattr("capital_cli.services.trading.get_risk_engine", lambda: risk)
        monkeypatch.setattr("capital_cli.services.trading.get_config", lambda: config)
        monkeypatch.setattr("capital_cli.services.trading.wait_for_confirmation", fake_wait)
        monkeypatch.setattr("capital_cli.services.trading.audit_mutation", fake_audit)
        return client, session, risk

    return _wire, audited, confirmed


# ----- Reads -----


async def test_list_positions_limit(wired):
    wire, _, _ = wired
    client, session, _ = wire(
        responses={"/positions": {"positions": [{"i": i} for i in range(5)]}}
    )
    out = await TradingService().list_positions(limit=2)
    assert session.logged_in == 1
    assert client.calls[0] == ("GET", "/positions", {})
    assert out["positions"] == [{"i": 0}, {"i": 1}]


async def test_list_positions_no_limit(wired):
    wire, _, _ = wired
    client, _, _ = wire(
        responses={"/positions": {"positions": [{"i": i} for i in range(5)]}}
    )
    out = await TradingService().list_positions()
    assert len(out["positions"]) == 5


async def test_get_position(wired):
    wire, _, _ = wired
    client, _, _ = wire(responses={"/positions/D1": {"position": {"dealId": "D1"}}})
    out = await TradingService().get_position("D1")
    assert client.calls[0] == ("GET", "/positions/D1", {})
    assert out["position"]["dealId"] == "D1"


async def test_list_orders_limit(wired):
    wire, _, _ = wired
    client, _, _ = wire(
        responses={"/workingorders": {"workingOrders": [{"i": i} for i in range(5)]}}
    )
    out = await TradingService().list_orders(limit=3)
    assert client.calls[0] == ("GET", "/workingorders", {})
    assert out["workingOrders"] == [{"i": 0}, {"i": 1}, {"i": 2}]


# ----- execute-position -----


async def test_execute_position_blocked_without_confirm(wired):
    wire, audited, confirmed = wired
    risk = _FakeRisk(guard_raises=ConfirmRequiredError())
    client, _, _ = wire(risk=risk)
    with pytest.raises(ConfirmRequiredError):
        await TradingService().execute_position("PV1", confirm=False)
    # Guard ran with confirm=False, but NO HTTP, NO increment, NO audit.
    assert risk.guard_calls == [{"confirm": False, "preview_id": "PV1"}]
    assert client.calls == []
    assert risk.claimed == []
    assert risk.increment_calls == 0
    assert audited == []


async def test_execute_position_blocked_at_open_limit(wired):
    wire, audited, _ = wired
    risk = _FakeRisk(limit_raises=RiskLimitError("limit reached"))
    client, _, _ = wire(
        risk=risk, responses={"/positions": {"positions": [{"position": {}}]}}
    )
    with pytest.raises(RiskLimitError):
        await TradingService().execute_position("PV1", confirm=True)
    # Open positions were fetched and the limit was checked; no POST/increment/audit.
    assert client.calls == [("GET", "/positions", {})]
    assert risk.limit_calls == [1]
    assert risk.claimed == []
    assert risk.increment_calls == 0
    assert audited == []


async def test_execute_position_happy_path(wired):
    wire, audited, confirmed = wired
    risk = _FakeRisk(normalized={"epic": "GOLD", "direction": "BUY", "size": 1.0})
    # Both GET /positions (open-position count source) and POST /positions share
    # this payload: it has no "positions" key (count 0) and carries dealReference
    # for the POST response.
    client, _, _ = wire(risk=risk, responses={"/positions": {"dealReference": "o_x"}})
    out = await TradingService().execute_position("PV1", confirm=True, timeout_s=30.0)

    # Sequence: guard -> open-positions fetch -> limit -> preview -> POST
    assert risk.guard_calls == [{"confirm": True, "preview_id": "PV1"}]
    assert risk.guard_accounts == ["ACC1"]
    assert risk.limit_calls == [0]  # empty positions list from {"dealReference"...}
    assert client.calls[0] == ("GET", "/positions", {})
    post = client.calls[1]
    assert post[0] == "POST"
    assert post[1] == "/positions"
    assert post[2]["json"] == {"epic": "GOLD", "direction": "BUY", "size": 1.0}
    assert post[2]["rate_limit_type"] == "trading"
    assert post[2]["account"] == "ACC1"
    assert risk.increment_calls == 1
    assert risk.events == ["guard", "GET", "limit", "claim", "POST", "record", "increment"]
    assert risk.claimed == ["PV1"]
    assert risk.recorded == [("PV1", "o_x")]
    assert risk.released == []
    assert confirmed == [("o_x", 30.0)]
    assert out["confirmation"] == {"status": "ACCEPTED"}
    assert out["active_account_id"] == "ACC1"
    assert audited[0]["command"] == "execute-position"
    assert audited[0]["preview_id"] == "PV1"
    assert audited[0]["deal_reference"] == "o_x"
    assert audited[0]["status"] == "ACCEPTED"
    assert audited[0]["epic"] == "GOLD"
    assert audited[0]["size"] == 1.0


async def test_execute_position_no_wait_skips_confirmation(wired):
    wire, audited, confirmed = wired
    risk = _FakeRisk()
    client, _, _ = wire(risk=risk, responses={"/positions": {"dealReference": "o_x"}})
    out = await TradingService().execute_position("PV1", confirm=True, wait=False)
    assert confirmed == []
    assert "confirmation" not in out
    # Audit still happens with SUBMITTED status.
    assert audited[0]["status"] == "SUBMITTED"


# ----- execute-order -----


async def test_execute_working_order_happy_path(wired):
    wire, audited, confirmed = wired
    risk = _FakeRisk(
        normalized={
            "epic": "GOLD",
            "direction": "BUY",
            "size": 1.0,
            "type": "LIMIT",
            "level": 1900.0,
        }
    )
    client, _, _ = wire(risk=risk, responses={"/workingorders": {"dealReference": "o_y"}})
    await TradingService().execute_working_order("PV2", confirm=True)
    # No open-position limit check for working orders.
    assert risk.limit_calls == []
    post = client.calls[0]
    assert post[0] == "POST"
    assert post[1] == "/workingorders"
    assert post[2]["rate_limit_type"] == "trading"
    assert post[2]["account"] == "ACC1"
    assert post[2]["json"]["type"] == "LIMIT"
    assert post[2]["json"]["level"] == 1900.0
    assert risk.increment_calls == 1
    assert risk.events == ["guard", "claim", "POST", "record", "increment"]
    assert risk.claimed == ["PV2"]
    assert risk.recorded == [("PV2", "o_y")]
    assert audited[0]["command"] == "execute-order"
    assert audited[0]["deal_reference"] == "o_y"


async def test_execute_working_order_blocked_without_confirm(wired):
    wire, audited, _ = wired
    risk = _FakeRisk(guard_raises=ConfirmRequiredError())
    client, _, _ = wire(risk=risk)
    with pytest.raises(ConfirmRequiredError):
        await TradingService().execute_working_order("PV2", confirm=False)
    assert client.calls == []
    assert risk.claimed == []
    assert risk.increment_calls == 0
    assert audited == []


# ----- close -----


async def test_close_position_happy_path(wired):
    wire, audited, confirmed = wired
    risk = _FakeRisk()
    client, _, _ = wire(risk=risk, responses={"/positions/D1": {"dealReference": "o_c"}})
    out = await TradingService().close_position("D1", confirm=True, timeout_s=20.0)
    assert risk.guard_calls == [{"confirm": True, "preview_id": None}]
    assert client.calls[0] == ("DELETE", "/positions/D1", {"account": "ACC1"})
    assert confirmed == [("o_c", 20.0)]
    assert out["active_account_id"] == "ACC1"
    assert audited[0]["command"] == "close"
    assert audited[0]["deal_reference"] == "o_c"


async def test_close_position_blocked_without_confirm(wired):
    wire, audited, _ = wired
    risk = _FakeRisk(guard_raises=ConfirmRequiredError())
    client, _, _ = wire(risk=risk)
    with pytest.raises(ConfirmRequiredError):
        await TradingService().close_position("D1", confirm=False)
    assert client.calls == []
    assert audited == []


# ----- cancel -----


async def test_cancel_order_happy_path(wired):
    wire, audited, confirmed = wired
    risk = _FakeRisk()
    client, _, _ = wire(risk=risk, responses={"/workingorders/D2": {"dealReference": "o_z"}})
    await TradingService().cancel_order("D2", confirm=True)
    assert client.calls[0] == ("DELETE", "/workingorders/D2", {"account": "ACC1"})
    assert audited[0]["command"] == "cancel"
    assert audited[0]["deal_reference"] == "o_z"


async def test_cancel_order_blocked_without_confirm(wired):
    wire, audited, _ = wired
    risk = _FakeRisk(guard_raises=ConfirmRequiredError())
    client, _, _ = wire(risk=risk)
    with pytest.raises(ConfirmRequiredError):
        await TradingService().cancel_order("D2", confirm=False)
    assert client.calls == []
    assert audited == []


# ----- amend -----


async def test_amend_position_happy_path(wired):
    wire, audited, _ = wired
    risk = _FakeRisk()
    client, _, _ = wire(
        risk=risk,
        responses={
            "/positions/D1": {
                "position": {"dealId": "D1", "direction": "BUY"},
                "market": {"bid": 1.0},
                "dealReference": "o_a",
            }
        },
    )
    await TradingService().amend_position("D1", body={"stopLevel": 100.0}, confirm=True)
    put = client.calls[-1]
    assert put[0] == "PUT"
    assert put[1] == "/positions/D1"
    assert put[2]["json"] == {"stopLevel": 100.0}
    assert audited[0]["command"] == "amend-position"


async def test_amend_order_happy_path(wired):
    wire, audited, _ = wired
    risk = _FakeRisk()
    client, _, _ = wire(
        risk=risk,
        responses={
            "/workingorders/D2": {"dealReference": "o_b"},
            "/workingorders": {"workingOrders": [{"workingOrderData": {"dealId": "D2"}}]},
        },
    )
    await TradingService().amend_order("D2", body={"level": 2300.0}, confirm=True)
    put = client.calls[-1]
    assert put[0] == "PUT"
    assert put[1] == "/workingorders/D2"
    assert put[2]["json"] == {"level": 2300.0}
    assert audited[0]["command"] == "amend-order"


async def test_amend_position_blocked_without_confirm(wired):
    wire, audited, _ = wired
    risk = _FakeRisk(guard_raises=ConfirmRequiredError())
    client, _, _ = wire(risk=risk)
    with pytest.raises(ConfirmRequiredError):
        await TradingService().amend_position("D1", body={"stopLevel": 100.0}, confirm=False)
    assert client.calls == []
    assert audited == []


# ----- amend: keep what the caller did not mention -----


def _m(current, body, remove_stop=False, remove_profit=False, close_price=None):
    return merge_amend_body(
        current,
        body,
        remove_stop=remove_stop,
        remove_profit=remove_profit,
        close_price=close_price,
    )


POS = {"stopLevel": 90.0, "profitLevel": 120.0, "guaranteedStop": False, "trailingStop": False}


def test_merge_stop_changed_keeps_profit():
    assert _m(POS, {"stopLevel": 95.0}) == {"stopLevel": 95.0, "profitLevel": 120.0}


def test_merge_profit_changed_keeps_stop():
    assert _m(POS, {"profitLevel": 130.0}) == {"stopLevel": 90.0, "profitLevel": 130.0}


def test_merge_nothing_current_invents_nothing():
    assert _m({}, {"stopLevel": 95.0}) == {"stopLevel": 95.0}
    assert _m({"guaranteedStop": False}, {"profitLevel": 1.0}) == {"profitLevel": 1.0}


def test_merge_remove_stop_keeps_profit():
    assert _m(POS, {}, remove_stop=True) == {"profitLevel": 120.0}


def test_merge_remove_both_is_empty():
    assert _m(POS, {}, remove_stop=True, remove_profit=True) == {}


def test_merge_remove_profit_keeps_stop():
    assert _m(POS, {}, remove_profit=True) == {"stopLevel": 90.0}


def test_merge_remove_stop_drops_guaranteed_and_trailing():
    cur = {"stopLevel": 90.0, "guaranteedStop": True, "trailingStop": True}
    assert _m(cur, {}, remove_stop=True, close_price=100.0) == {}


def test_merge_trailing_untouched_sends_distance():
    cur = {"stopLevel": 90.0, "trailingStop": True}
    assert _m(cur, {"profitLevel": 130.0}, close_price=100.25) == {
        "trailingStop": True,
        "stopDistance": 10.25,
        "profitLevel": 130.0,
    }


def test_merge_trailing_untouched_without_close_price_sends_level():
    cur = {"stopLevel": 90.0, "trailingStop": True}
    assert _m(cur, {"profitLevel": 130.0}) == {"stopLevel": 90.0, "profitLevel": 130.0}


def test_merge_trailing_current_stop_level_given_no_trailing_flag():
    cur = {"stopLevel": 90.0, "trailingStop": True}
    assert _m(cur, {"stopLevel": 92.0}, close_price=100.0) == {"stopLevel": 92.0}


def test_merge_trailing_current_stop_distance_given_carries_trailing():
    cur = {"stopLevel": 90.0, "trailingStop": True}
    assert _m(cur, {"stopDistance": 5.0}, close_price=100.0) == {
        "stopDistance": 5.0,
        "trailingStop": True,
    }


def test_merge_guaranteed_carried_and_caller_wins():
    cur = {"stopLevel": 90.0, "guaranteedStop": True}
    assert _m(cur, {"profitLevel": 5.0}) == {
        "stopLevel": 90.0,
        "guaranteedStop": True,
        "profitLevel": 5.0,
    }
    assert _m(cur, {"stopLevel": 91.0, "guaranteedStop": False}) == {
        "stopLevel": 91.0,
        "guaranteedStop": False,
    }
    assert _m(cur, {"stopLevel": 91.0}) == {"stopLevel": 91.0, "guaranteedStop": True}


def test_merge_none_values_ignored():
    assert _m(POS, {"stopLevel": None, "profitLevel": 130.0}) == {
        "stopLevel": 90.0,
        "profitLevel": 130.0,
    }


ORD = {
    "orderLevel": 50.0,
    "timeInForce": "GOOD_TILL_DATE",
    "goodTillDate": "2026-12-02T13:00:33.000",
    "goodTillDateUTC": "2026-12-02T11:00:33.000",
    "stopLevel": 40.0,
    "profitLevel": 70.0,
    "guaranteedStop": False,
    "trailingStop": False,
}


def test_merge_order_level_only_keeps_everything():
    assert _m(ORD, {"level": 55.0}) == {
        "level": 55.0,
        "goodTillDate": "2026-12-02T11:00:33",
        "stopLevel": 40.0,
        "profitLevel": 70.0,
    }


def test_merge_order_no_level_change_keeps_level():
    assert _m(ORD, {"stopLevel": 41.0})["level"] == 50.0


def test_merge_order_caller_expiry_wins():
    assert _m(ORD, {"goodTillDate": "2027-01-01T00:00:00"})["goodTillDate"] == (
        "2027-01-01T00:00:00"
    )


def test_merge_order_no_expiry_when_not_gtd():
    cur = dict(ORD, timeInForce="GOOD_TILL_CANCELLED")
    assert "goodTillDate" not in _m(cur, {"level": 55.0})


def test_merge_position_never_sends_level():
    assert "level" not in _m({"level": 100.0, "stopLevel": 90.0}, {"profitLevel": 1.0})


_POSITION = {
    "position": {"dealId": "D1", "direction": "BUY", **POS},
    "market": {"bid": 100.0, "offer": 101.0},
}


async def test_amend_position_merges_and_reports_request(wired):
    wire, audited, _ = wired
    risk = _FakeRisk()
    client, _, _ = wire(
        risk=risk,
        responses={"/positions/D1": dict(_POSITION, dealReference="o_a")},
    )
    out = await TradingService().amend_position(
        "D1", body={"profitLevel": 130.0}, confirm=True, wait=False
    )
    assert [c[0] for c in client.calls] == ["GET", "PUT"]
    assert risk.events.index("guard") < risk.events.index("GET")
    assert client.calls[1][2]["json"] == {"stopLevel": 90.0, "profitLevel": 130.0}
    assert out["amend_request"] == {"stopLevel": 90.0, "profitLevel": 130.0}


async def test_amend_position_trading_disabled_makes_no_http(wired):
    wire, audited, _ = wired
    client, _, _ = wire(risk=_FakeRisk(guard_raises=ConfirmRequiredError()))
    with pytest.raises(ConfirmRequiredError):
        await TradingService().amend_position("D1", body={"profitLevel": 1.0}, confirm=False)
    assert client.calls == []


async def test_amend_position_sell_uses_offer_for_trailing(wired):
    wire, _, _ = wired
    pos = {
        "position": {
            "dealId": "D1",
            "direction": "SELL",
            "stopLevel": 110.0,
            "trailingStop": True,
        },
        "market": {"bid": 100.0, "offer": 101.0},
    }
    client, _, _ = wire(responses={"/positions/D1": dict(pos, dealReference="o")})
    await TradingService().amend_position(
        "D1", body={"profitLevel": 50.0}, confirm=True, wait=False
    )
    assert client.calls[1][2]["json"] == {
        "trailingStop": True,
        "stopDistance": 9.0,
        "profitLevel": 50.0,
    }


async def test_amend_position_remove_stop(wired):
    wire, _, _ = wired
    client, _, _ = wire(responses={"/positions/D1": dict(_POSITION, dealReference="o")})
    out = await TradingService().amend_position(
        "D1", body={}, confirm=True, wait=False, remove_stop=True
    )
    assert client.calls[1][2]["json"] == {"profitLevel": 120.0}
    assert out["amend_request"] == {"profitLevel": 120.0}


async def test_amend_nothing_to_amend(wired):
    wire, _, _ = wired
    client, _, _ = wire()
    with pytest.raises(CapitalCLIError) as ei:
        await TradingService().amend_position("D1", body={"stopLevel": None}, confirm=True)
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    assert ei.value.message == (
        "Nothing to amend: give at least one field to change, or remove the stop or take-profit."
    )
    assert client.calls == []


@pytest.mark.parametrize("method", ["amend_position", "amend_order"])
async def test_amend_remove_conflicts(wired, method):
    wire, _, _ = wired
    client, _, _ = wire()
    svc = getattr(TradingService(), method)
    with pytest.raises(CapitalCLIError) as ei:
        await svc("D1", body={"stopDistance": 3.0}, confirm=True, remove_stop=True)
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    assert ei.value.message == (
        "remove_stop cannot be combined with a new stop (stopLevel, stopDistance or stopAmount)."
    )
    with pytest.raises(CapitalCLIError) as ei:
        await svc("D1", body={"profitAmount": 3.0}, confirm=True, remove_profit=True)
    assert ei.value.message == (
        "remove_profit cannot be combined with a new take-profit "
        "(profitLevel, profitDistance or profitAmount)."
    )
    assert client.calls == []


async def test_amend_order_merges_from_list(wired):
    wire, _, _ = wired
    listing = {
        "workingOrders": [
            {"workingOrderData": {"dealId": "OTHER", "orderLevel": 1.0}},
            {"workingOrderData": dict(ORD, dealId="D2")},
        ]
    }
    client, _, _ = wire(
        responses={"/workingorders": listing, "/workingorders/D2": {"dealReference": "o"}}
    )
    out = await TradingService().amend_order("D2", body={"level": 55.0}, confirm=True, wait=False)
    assert [(c[0], c[1]) for c in client.calls] == [
        ("GET", "/workingorders"),
        ("PUT", "/workingorders/D2"),
    ]
    expected = {
        "level": 55.0,
        "goodTillDate": "2026-12-02T11:00:33",
        "stopLevel": 40.0,
        "profitLevel": 70.0,
    }
    assert client.calls[1][2]["json"] == expected
    assert out["amend_request"] == expected


async def test_amend_order_unknown_is_not_found(wired):
    wire, _, _ = wired
    client, _, _ = wire(responses={"/workingorders": {"workingOrders": []}})
    with pytest.raises(CapitalCLIError) as ei:
        await TradingService().amend_order("D9", body={"level": 1.0}, confirm=True)
    assert ei.value.code == ErrorCode.NOT_FOUND
    assert ei.value.message == "Working order D9 not found."
    assert [c[0] for c in client.calls] == ["GET"]


def test_merge_trailing_untouched_caller_trailing_true_sends_distance():
    cur = {"stopLevel": 90.0, "trailingStop": True}
    assert _m(cur, {"trailingStop": True}, close_price=100.0) == {
        "trailingStop": True,
        "stopDistance": 10.0,
    }


def test_merge_trailing_untouched_caller_trailing_false_keeps_fixed_stop():
    cur = {"stopLevel": 90.0, "trailingStop": True}
    assert _m(cur, {"trailingStop": False}, close_price=100.0) == {
        "stopLevel": 90.0,
        "trailingStop": False,
    }


def test_merge_flags_only_with_non_trailing_stop():
    cur = {"stopLevel": 90.0, "trailingStop": False, "guaranteedStop": False}
    assert _m(cur, {"guaranteedStop": True}) == {"stopLevel": 90.0, "guaranteedStop": True}
    assert _m(cur, {"trailingStop": True}) == {"stopLevel": 90.0, "trailingStop": True}


def test_merge_zero_levels_are_carried():
    assert _m({"stopLevel": 0.0, "profitLevel": 0.0}, {"guaranteedStop": True}) == {
        "stopLevel": 0.0,
        "profitLevel": 0.0,
        "guaranteedStop": True,
    }
    assert _m({"orderLevel": 0.0}, {"stopLevel": 1.0})["level"] == 0.0


def test_merge_stop_distance_replaces_old_level_when_not_trailing():
    cur = {"stopLevel": 90.0, "trailingStop": False}
    assert _m(cur, {"stopDistance": 5.0}) == {"stopDistance": 5.0}


@pytest.mark.parametrize(
    "direction,expected",
    [("BUY", 9.0), ("SELL", 8.0), (None, None), ("HOLD", None)],
)
async def test_amend_position_close_price_by_direction(wired, direction, expected):
    wire, _, _ = wired
    position = {"dealId": "D1", "stopLevel": 91.0, "trailingStop": True}
    if direction:
        position["direction"] = direction
    client, _, _ = wire(
        responses={
            "/positions/D1": {
                "position": position,
                "market": {"bid": 100.0, "offer": 99.0},
                "dealReference": "o",
            }
        }
    )
    await TradingService().amend_position("D1", body={"profitLevel": 1.0}, confirm=True, wait=False)
    sent = client.calls[1][2]["json"]
    if expected is None:
        assert sent == {"stopLevel": 91.0, "profitLevel": 1.0}
    else:
        assert sent == {"trailingStop": True, "stopDistance": expected, "profitLevel": 1.0}


@pytest.mark.parametrize("payload", [{}, {"position": None}, {"position": {}}, {"position": []}])
async def test_amend_position_unreadable_current_is_not_found(wired, payload):
    wire, _, _ = wired
    client, _, _ = wire(responses={"/positions/D1": payload})
    with pytest.raises(CapitalCLIError) as ei:
        await TradingService().amend_position("D1", body={"profitLevel": 1.0}, confirm=True)
    assert ei.value.code == ErrorCode.NOT_FOUND
    assert ei.value.message == "Position D1 not found."
    assert [c[0] for c in client.calls] == ["GET"]


async def test_amend_order_skips_malformed_entries(wired):
    wire, _, _ = wired
    client, _, _ = wire(
        responses={
            "/workingorders": {
                "workingOrders": [None, "x", {}, {"workingOrderData": None}]
            }
        }
    )
    with pytest.raises(CapitalCLIError) as ei:
        await TradingService().amend_order("D2", body={"level": 1.0}, confirm=True)
    assert ei.value.code == ErrorCode.NOT_FOUND
    assert [c[0] for c in client.calls] == ["GET"]


@pytest.mark.parametrize(
    "utc", [None, "", "2026-12-02", "2026-12-02T11:00", 20261202, "MISSING"]
)
async def test_amend_order_refuses_unreported_utc_expiry(wired, utc):
    wire, _, _ = wired
    order = {k: v for k, v in ORD.items() if k != "goodTillDateUTC"}
    if utc != "MISSING":
        order["goodTillDateUTC"] = utc
    client, _, _ = wire(
        responses={
            "/workingorders": {"workingOrders": [{"workingOrderData": dict(order, dealId="D2")}]}
        }
    )
    with pytest.raises(CapitalCLIError) as ei:
        await TradingService().amend_order("D2", body={"level": 55.0}, confirm=True, wait=False)
    assert ei.value.code == ErrorCode.UPSTREAM_ERROR
    assert ei.value.message == (
        "Working order D2 has an expiry that the broker did not report in UTC. "
        "Pass the expiry explicitly to amend this order."
    )
    assert [c[0] for c in client.calls] == ["GET"]


async def test_amend_order_unreported_utc_expiry_with_explicit_expiry_proceeds(wired):
    wire, _, _ = wired
    order = {k: v for k, v in ORD.items() if k != "goodTillDateUTC"}
    client, _, _ = wire(
        responses={
            "/workingorders": {"workingOrders": [{"workingOrderData": dict(order, dealId="D2")}]},
            "/workingorders/D2": {"dealReference": "o"},
        }
    )
    await TradingService().amend_order(
        "D2", body={"goodTillDate": "2026-12-03T10:00:00"}, confirm=True, wait=False
    )
    assert [c[0] for c in client.calls] == ["GET", "PUT"]
    assert client.calls[1][2]["json"]["goodTillDate"] == "2026-12-03T10:00:00"


async def test_amend_order_good_till_cancelled_without_utc_proceeds(wired):
    wire, _, _ = wired
    order = {"orderLevel": 50.0, "timeInForce": "GOOD_TILL_CANCELLED", "dealId": "D2"}
    client, _, _ = wire(
        responses={
            "/workingorders": {"workingOrders": [{"workingOrderData": order}]},
            "/workingorders/D2": {"dealReference": "o"},
        }
    )
    await TradingService().amend_order("D2", body={"level": 55.0}, confirm=True, wait=False)
    assert [c[0] for c in client.calls] == ["GET", "PUT"]
