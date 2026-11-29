"""Executing a stored preview whose checks failed is refused with the failed checks."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from capital_cli.core.config import reset_config
from capital_cli.core.errors import ErrorCode, PreviewError
from capital_cli.core.models import PreviewResult, RiskCheck
from capital_cli.core.risk import get_risk_engine, reset_risk_engine
from capital_cli.core.state import get_state_store, reset_state_store
from capital_cli.services.trading import TradingService

PREVIEW_ID = "pv-failed-1"


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def get(self, path: str, **kw: Any) -> Any:
        self.calls.append(("GET", path))
        raise AssertionError("no request expected")

    async def post(self, path: str, **kw: Any) -> Any:
        self.calls.append(("POST", path))
        raise AssertionError("no request expected")


class _Session:
    account_id = "ACC1"

    async def ensure_logged_in(self) -> None:
        return None


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_ALLOW_TRADING", "true")
    monkeypatch.setenv("CAP_ALLOWED_EPICS", "GOLD")
    monkeypatch.setenv("CAP_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    fake = _Client()
    monkeypatch.setattr("capital_cli.services.trading.get_client", lambda: fake)
    monkeypatch.setattr("capital_cli.core.risk.get_client", lambda: fake)
    monkeypatch.setattr("capital_cli.services.trading.get_session_manager", lambda: _Session())
    for reset in (reset_config, reset_state_store, reset_risk_engine):
        reset()
    yield fake
    for reset in (reset_config, reset_state_store, reset_risk_engine):
        reset()


def _seed_failed() -> None:
    get_state_store().save_preview(
        PreviewResult(
            preview_id=PREVIEW_ID,
            normalized_request={"epic": "GOLD", "direction": "BUY", "size": 1.0},
            checks=[
                RiskCheck(check="trading_enabled", passed=True, message="Trading is enabled"),
                RiskCheck(check="daily_order_limit", passed=False, message="Daily limit hit"),
            ],
            all_checks_passed=False,
        )
    )


def _order_count() -> int:
    return get_state_store().get_order_count(datetime.now(timezone.utc).date().isoformat())


async def test_execute_position_refuses_failed_preview(client: _Client) -> None:
    _seed_failed()
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_position(PREVIEW_ID, confirm=True, wait=False)
    exc = exc_info.value
    assert exc.code == ErrorCode.PREVIEW_CHECKS_FAILED
    assert exc.message == (
        f"Preview {PREVIEW_ID} did not pass its checks and cannot be executed: "
        "daily_order_limit: Daily limit hit. Fix the cause and create a new preview."
    )
    assert exc.details["failed_checks"] == [
        {"check": "daily_order_limit", "message": "Daily limit hit"}
    ]
    assert [c for c in client.calls if c[0] == "POST"] == []
    assert _order_count() == 0
    assert get_risk_engine().get_preview(PREVIEW_ID).executed_at is None


async def test_execute_working_order_refuses_failed_preview(client: _Client) -> None:
    _seed_failed()
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_working_order(PREVIEW_ID, confirm=True, wait=False)
    assert exc_info.value.code == ErrorCode.PREVIEW_CHECKS_FAILED
    assert client.calls == []
    assert _order_count() == 0
