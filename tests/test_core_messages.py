"""Messages raised by core/services/sdk name the setting to change and carry no CLI flags."""

import pathlib
import re
from unittest.mock import MagicMock

import pytest

from capital_cli.core.config import get_config
from capital_cli.core.models import (
    Direction,
    PreviewPositionRequest,
    PreviewWorkingOrderRequest,
    WorkingOrderType,
)
from capital_cli.core.risk import RiskEngine


def test_no_cli_flags_in_core_or_services_strings():
    root = pathlib.Path(__file__).parents[1] / "capital_cli"
    offenders = []
    for sub in ("core", "services", "sdk"):
        for f in (root / sub).rglob("*.py"):
            for n, line in enumerate(f.read_text().splitlines(), 1):
                code = line.split("#", 1)[0]
                if re.search(r"""["'][^"']*--[a-z][a-z-]+""", code):
                    offenders.append(f"{f.name}:{n}: {line.strip()}")
    assert offenders == []


@pytest.fixture
def cfg():
    c = get_config()
    saved = (
        c.cap_allow_trading,
        c.cap_allowed_epics,
        c.cap_max_position_size,
        c.cap_max_working_order_size,
        c.cap_max_orders_per_day,
    )
    c.cap_allow_trading = True
    c.cap_allowed_epics = "ALL"
    yield c
    (
        c.cap_allow_trading,
        c.cap_allowed_epics,
        c.cap_max_position_size,
        c.cap_max_working_order_size,
        c.cap_max_orders_per_day,
    ) = saved


def _engine(*, min_size=0.01, max_size=1000.0, increment=0.01):
    from unittest.mock import AsyncMock

    engine = RiskEngine()
    engine._get_market_details = AsyncMock(
        return_value={
            "dealingRules": {
                "minDealSize": {"value": min_size},
                "maxDealSize": {"value": max_size},
                "minSizeIncrement": {"value": increment},
            },
            "snapshot": {"bid": 1.0, "offer": 1.1},
        }
    )
    return engine


def _failed(result, name):
    return next(c for c in result.checks if c.check == name and not c.passed)


def test_daily_limit_message(cfg):
    cfg.cap_max_orders_per_day = 20
    engine = RiskEngine()
    engine.state = MagicMock()
    engine.state.get_order_count.return_value = 20
    check = engine._check_daily_limit()
    assert check.passed is False
    assert check.message == (
        "Daily order limit reached (20/20 today, resets at 00:00 UTC). "
        "The limit is set by CAP_MAX_ORDERS_PER_DAY."
    )


def test_daily_limit_passing_message_unchanged(cfg):
    cfg.cap_max_orders_per_day = 20
    engine = RiskEngine()
    engine.state = MagicMock()
    engine.state.get_order_count.return_value = 3
    assert engine._check_daily_limit().message == "Daily orders: 3/20"


async def test_position_size_policy_message_with_broker_minimum(cfg):
    cfg.cap_max_position_size = 1.0
    engine = _engine(min_size=100.0, increment=1.0)
    result = await engine.preview_position(
        PreviewPositionRequest(epic="EURUSD", direction=Direction.BUY, size=100.0)
    )
    assert _failed(result, "max_position_size").message == (
        "Size 100.0 exceeds the limit of 1.0 set by CAP_MAX_POSITION_SIZE. "
        "The broker minimum for EURUSD is 100.0, so EURUSD cannot be traded under this limit."
    )


async def test_position_size_policy_message_without_minimum_sentence(cfg):
    cfg.cap_max_position_size = 1.0
    engine = _engine()
    result = await engine.preview_position(
        PreviewPositionRequest(epic="EURUSD", direction=Direction.BUY, size=2.0)
    )
    assert _failed(result, "max_position_size").message == (
        "Size 2.0 exceeds the limit of 1.0 set by CAP_MAX_POSITION_SIZE."
    )


async def test_working_order_size_policy_names_its_setting(cfg):
    cfg.cap_max_working_order_size = 1.0
    engine = _engine()
    result = await engine.preview_working_order(
        PreviewWorkingOrderRequest(
            epic="EURUSD",
            direction=Direction.BUY,
            type=WorkingOrderType.LIMIT,
            level=1.0,
            size=2.0,
        )
    )
    assert _failed(result, "max_working_order_size").message == (
        "Size 2.0 exceeds the limit of 1.0 set by CAP_MAX_WORKING_ORDER_SIZE."
    )


async def test_increment_failure_sets_suggested_size(cfg):
    engine = _engine(min_size=0.001, increment=0.001)
    result = await engine.preview_position(
        PreviewPositionRequest(epic="BTCUSD", direction=Direction.BUY, size=0.0015)
    )
    assert _failed(result, "size").message == (
        "Size 0.0015 is not a multiple of the broker increment 0.001. Nearest valid size is 0.002."
    )
    assert result.suggested_size == 0.002


def test_confirm_required_default_message_has_no_flag():
    from capital_cli.core.errors import ConfirmRequiredError

    assert ConfirmRequiredError().message == "Explicit confirmation required."


def test_demo_topup_live_message():
    from capital_cli.services import accounts

    assert "--demo" not in pathlib.Path(accounts.__file__).read_text()
