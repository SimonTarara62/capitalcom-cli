"""A preview is bound to the account it was created on."""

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

REQUEST: dict[str, Any] = {"epic": "GOLD", "direction": "BUY", "size": 1.0}
ORDER_REQUEST: dict[str, Any] = {**REQUEST, "type": "LIMIT", "level": 1900.0}


class _Resp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def get(self, path: str, **kw: Any) -> _Resp:
        self.calls.append(("GET", path))
        return _Resp({"positions": []})

    async def post(self, path: str, **kw: Any) -> _Resp:
        self.calls.append(("POST", path))
        return _Resp({"dealReference": "o_ref1"})


class _Session:
    account_id: str | None = "ACC1"

    async def ensure_logged_in(self) -> None:
        return None


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_ALLOW_TRADING", "true")
    monkeypatch.setenv("CAP_ALLOWED_EPICS", "GOLD")
    monkeypatch.setenv("CAP_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    fake = _Client()
    session = _Session()
    monkeypatch.setattr("capital_cli.services.trading.get_client", lambda: fake)
    monkeypatch.setattr("capital_cli.core.risk.get_client", lambda: fake)
    monkeypatch.setattr("capital_cli.services.trading.get_session_manager", lambda: session)
    for reset in (reset_config, reset_state_store, reset_risk_engine):
        reset()
    yield fake, session
    for reset in (reset_config, reset_state_store, reset_risk_engine):
        reset()


def _seed(preview_id: str, request: dict[str, Any], account_id: str | None) -> None:
    get_state_store().save_preview(
        PreviewResult(
            preview_id=preview_id,
            normalized_request=request,
            checks=[RiskCheck(check="trading_enabled", passed=True, message="ok")],
            all_checks_passed=True,
            account_id=account_id,
        )
    )


def _count() -> int:
    return get_state_store().get_order_count(datetime.now(timezone.utc).date().isoformat())


def _message(preview_id: str) -> str:
    return (
        f"Preview {preview_id} was created on account ACC1, but the active account is ACC2. "
        "Switch back to account ACC1 or create a new preview."
    )


async def test_execute_position_on_other_account_is_refused_and_leaves_preview_unclaimed(env):
    fake, session = env
    _seed("pv-1", REQUEST, "ACC1")
    session.account_id = "ACC2"
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_position("pv-1", confirm=True, wait=False)
    assert exc_info.value.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert exc_info.value.message == _message("pv-1")
    assert fake.calls == []
    assert _count() == 0
    assert get_risk_engine().get_preview("pv-1").executed_at is None
    assert get_state_store().load_preview("pv-1").executed_at is None  # type: ignore[union-attr]

    session.account_id = "ACC1"
    data = await TradingService().execute_position("pv-1", confirm=True, wait=False)
    assert data["dealReference"] == "o_ref1"
    assert _count() == 1


async def test_execute_working_order_on_other_account_is_refused(env):
    fake, session = env
    _seed("pv-2", ORDER_REQUEST, "ACC1")
    session.account_id = "ACC2"
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_working_order("pv-2", confirm=True, wait=False)
    assert exc_info.value.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert exc_info.value.message == _message("pv-2")
    assert fake.calls == []
    assert _count() == 0
    assert get_risk_engine().get_preview("pv-2").executed_at is None

    session.account_id = "ACC1"
    await TradingService().execute_working_order("pv-2", confirm=True, wait=False)
    assert _count() == 1


async def test_legacy_preview_without_account_executes(env):
    _, session = env
    _seed("pv-3", REQUEST, None)
    session.account_id = "ACC2"
    data = await TradingService().execute_position("pv-3", confirm=True, wait=False)
    assert data["dealReference"] == "o_ref1"


async def test_caller_without_account_is_not_refused(env):
    _, session = env
    _seed("pv-4", REQUEST, "ACC1")
    session.account_id = None
    data = await TradingService().execute_position("pv-4", confirm=True, wait=False)
    assert data["dealReference"] == "o_ref1"


async def test_service_preview_records_active_account(env, monkeypatch):
    async def details(self: Any, epic: str) -> dict[str, Any]:
        return {"dealingRules": {}, "snapshot": {"marketStatus": "TRADEABLE"}}

    monkeypatch.setattr("capital_cli.core.risk.RiskEngine._get_market_details", details)
    from capital_cli.core.models import Direction, PreviewPositionRequest

    result = await TradingService().preview_position(
        PreviewPositionRequest(epic="GOLD", direction=Direction.BUY, size=1.0)
    )
    assert result.account_id == "ACC1"


async def test_failed_checks_preview_on_other_account_reports_failed_checks(env):
    fake, session = env
    get_state_store().save_preview(
        PreviewResult(
            preview_id="pv-5",
            normalized_request=REQUEST,
            checks=[RiskCheck(check="trading_enabled", passed=False, message="Trading is off.")],
            all_checks_passed=False,
            account_id="ACC1",
        )
    )
    session.account_id = "ACC2"
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_position("pv-5", confirm=True, wait=False)
    assert exc_info.value.code == ErrorCode.PREVIEW_CHECKS_FAILED
    assert fake.calls == []
    assert _count() == 0


# --- a preview executes only as its own kind ---


async def test_working_order_preview_cannot_execute_as_position(env):
    fake, _ = env
    _seed("pv-6", ORDER_REQUEST, "ACC1")
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_position("pv-6", confirm=True, wait=False)
    assert exc_info.value.code == ErrorCode.INVALID_REQUEST
    assert exc_info.value.message == (
        "Preview pv-6 is a working-order preview. Execute it as a working order."
    )
    assert [c for c in fake.calls if c[0] == "POST"] == []
    assert _count() == 0
    assert get_risk_engine().get_preview("pv-6").executed_at is None
    assert get_state_store().load_preview("pv-6").executed_at is None  # type: ignore[union-attr]

    data = await TradingService().execute_working_order("pv-6", confirm=True, wait=False)
    assert data["dealReference"] == "o_ref1"
    assert fake.calls[-1] == ("POST", "/workingorders")
    assert _count() == 1


async def test_position_preview_cannot_execute_as_working_order(env):
    fake, _ = env
    _seed("pv-7", REQUEST, "ACC1")
    with pytest.raises(PreviewError) as exc_info:
        await TradingService().execute_working_order("pv-7", confirm=True, wait=False)
    assert exc_info.value.code == ErrorCode.INVALID_REQUEST
    assert exc_info.value.message == (
        "Preview pv-7 is a position preview. Execute it as a position."
    )
    assert fake.calls == []
    assert _count() == 0
    assert get_risk_engine().get_preview("pv-7").executed_at is None
    assert get_state_store().load_preview("pv-7").executed_at is None  # type: ignore[union-attr]

    data = await TradingService().execute_position("pv-7", confirm=True, wait=False)
    assert data["dealReference"] == "o_ref1"
    assert fake.calls[-1] == ("POST", "/positions")
    assert _count() == 1
