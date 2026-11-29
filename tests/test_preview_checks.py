"""exclusive_inputs and market_open preview checks (offline)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from capital_cli.core.config import get_config
from capital_cli.core.models import (
    Direction,
    PreviewPositionRequest,
    PreviewWorkingOrderRequest,
    WorkingOrderType,
)
from capital_cli.core.risk import RiskEngine

FULL_ORDER = [
    "trading_enabled",
    "epic_allowed",
    "exclusive_inputs",
    "daily_order_limit",
    "market_details",
    "market_open",
    "size",
]


@pytest.fixture
def cfg():
    cfg = get_config()
    cfg.cap_allow_trading = True
    cfg.cap_allowed_epics = "ALL"
    cfg.cap_max_position_size = 100.0
    cfg.cap_max_working_order_size = 100.0
    yield cfg


def _engine(snapshot: Any = None, *, with_snapshot: bool = True) -> RiskEngine:
    engine = RiskEngine()
    details: dict[str, Any] = {
        "dealingRules": {
            "minDealSize": {"value": 0.1},
            "maxDealSize": {"value": 1000.0},
            "minSizeIncrement": {"value": 0.1},
        }
    }
    if with_snapshot:
        details["snapshot"] = snapshot
    engine._get_market_details = AsyncMock(return_value=details)  # type: ignore[method-assign]
    return engine


def _snap(status: Any = "TRADEABLE") -> dict[str, Any]:
    snap: dict[str, Any] = {"bid": 2000.0, "offer": 2001.0}
    if status != "__missing__":
        snap["marketStatus"] = status
    return snap


def _position(**kw: Any) -> PreviewPositionRequest:
    return PreviewPositionRequest(epic="GOLD", direction=Direction.BUY, size=1.0, **kw)


def _order(**kw: Any) -> PreviewWorkingOrderRequest:
    return PreviewWorkingOrderRequest(
        epic="GOLD",
        direction=Direction.BUY,
        type=WorkingOrderType.LIMIT,
        level=1900.0,
        size=1.0,
        **kw,
    )


def _check(result, name):
    return next(c for c in result.checks if c.check == name)


CONFLICTS = [
    (
        {"stop_level": 1.0, "stop_distance": 5.0},
        "stop_level cannot be combined with stop_distance; give only one.",
    ),
    (
        {"stop_level": 1.0, "stop_amount": 5.0},
        "stop_level cannot be combined with stop_amount; give only one.",
    ),
    (
        {"profit_level": 1.0, "profit_distance": 5.0},
        "profit_level cannot be combined with profit_distance; give only one.",
    ),
    (
        {"profit_level": 1.0, "profit_amount": 5.0},
        "profit_level cannot be combined with profit_amount; give only one.",
    ),
]


@pytest.mark.parametrize(("kw", "message"), CONFLICTS)
async def test_exclusive_inputs_conflict_fails_early(cfg, kw, message):
    engine = _engine(_snap())
    result = await engine.preview_position(_position(**kw))
    assert result.all_checks_passed is False
    assert [c.check for c in result.checks] == [
        "trading_enabled",
        "epic_allowed",
        "exclusive_inputs",
    ]
    check = _check(result, "exclusive_inputs")
    assert check.passed is False
    assert check.message == message
    engine._get_market_details.assert_not_called()  # type: ignore[attr-defined]


async def test_exclusive_inputs_double_conflict_two_sentences(cfg):
    result = await _engine(_snap()).preview_position(
        _position(stop_level=1.0, stop_distance=5.0, profit_level=9.0, profit_amount=2.0)
    )
    assert _check(result, "exclusive_inputs").message == (
        "stop_level cannot be combined with stop_distance; give only one. "
        "profit_level cannot be combined with profit_amount; give only one."
    )


async def test_exclusive_inputs_distance_and_amount_together_is_not_refused(cfg):
    result = await _engine(_snap()).preview_position(_position(stop_distance=5.0, stop_amount=2.0))
    check = _check(result, "exclusive_inputs")
    assert check.passed is True
    assert check.message == "Stop and take-profit inputs are consistent."


async def test_exclusive_inputs_zero_counts_as_given(cfg):
    result = await _engine(_snap()).preview_position(_position(stop_level=0, stop_distance=5.0))
    assert _check(result, "exclusive_inputs").passed is False


async def test_exclusive_inputs_also_applies_to_working_orders(cfg):
    result = await _engine(_snap()).preview_working_order(_order(stop_level=1.0, stop_amount=1.0))
    assert _check(result, "exclusive_inputs").passed is False


async def test_check_order_position_preview(cfg):
    result = await _engine(_snap()).preview_position(_position())
    assert [c.check for c in result.checks] == [*FULL_ORDER, "max_position_size"]
    assert result.all_checks_passed is True


async def test_check_order_working_order_preview(cfg):
    result = await _engine(_snap()).preview_working_order(_order())
    assert [c.check for c in result.checks] == [*FULL_ORDER, "max_working_order_size"]
    assert result.all_checks_passed is True


async def test_market_open_tradeable_passes(cfg):
    result = await _engine(_snap()).preview_position(_position())
    check = _check(result, "market_open")
    assert check.passed is True
    assert check.message == "Market GOLD is open (status: TRADEABLE)."


async def test_closed_market_fails_position_preview_but_size_checks_still_run(cfg):
    result = await _engine(_snap("CLOSED")).preview_position(_position())
    assert result.all_checks_passed is False
    check = _check(result, "market_open")
    assert check.passed is False
    assert check.message == "Market GOLD is not open for trading (status: CLOSED)."
    names = [c.check for c in result.checks]
    assert names[-2:] == ["size", "max_position_size"]


async def test_closed_market_passes_working_order_preview(cfg):
    result = await _engine(_snap("CLOSED")).preview_working_order(_order())
    check = _check(result, "market_open")
    assert check.passed is True
    assert check.message == (
        "Market GOLD is not open (status: CLOSED); a working order can still be placed."
    )
    assert result.all_checks_passed is True


@pytest.mark.parametrize(
    "snapshot",
    [None, {}, {"bid": 1.0}, {"marketStatus": None}, {"marketStatus": 5}],
    ids=["no-snapshot", "empty", "no-status", "none-status", "non-string"],
)
async def test_missing_or_non_string_status_passes_as_not_reported(cfg, snapshot):
    engine = _engine(snapshot, with_snapshot=snapshot is not None)
    result = await engine.preview_position(_position())
    check = _check(result, "market_open")
    assert check.passed is True
    assert check.message == "Market status for GOLD was not reported."
    assert result.all_checks_passed is True


async def test_failed_size_check_keeps_requested_size_and_full_request(cfg):
    result = await _engine(_snap()).preview_position(
        PreviewPositionRequest(epic="GOLD", direction=Direction.BUY, size=0.01)
    )
    assert _check(result, "size").passed is False
    assert result.normalized_request["requested_size"] == 0.01
    assert result.normalized_request["epic"] == "GOLD"
    assert result.normalized_request["size"] == 0.01


async def test_passing_preview_has_no_requested_size(cfg):
    result = await _engine(_snap()).preview_position(_position())
    assert "requested_size" not in result.normalized_request


async def test_preview_stores_account_id(cfg):
    engine = _engine(_snap())
    result = await engine.preview_position(_position(), account_id="ACC1")
    assert result.account_id == "ACC1"
    assert engine.get_preview(result.preview_id).account_id == "ACC1"
    order = await engine.preview_working_order(_order(), account_id="ACC2")
    assert order.account_id == "ACC2"
    assert (await engine.preview_position(_position())).account_id is None


async def test_failed_preview_also_stores_account_id(cfg):
    result = await _engine(_snap("CLOSED")).preview_position(_position(), account_id="ACC1")
    assert result.all_checks_passed is False
    assert result.account_id == "ACC1"
