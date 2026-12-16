"""Behaviour tests: one preview may submit at most one order (CAP_PREVIEW_REUSE).

These run the REAL RiskEngine and a REAL StateStore on ``tmp_path`` with the
real ``audit_mutation`` writing to a temp file. Only the HTTP client and the
session manager are faked, so nothing touches the network.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from capital_cli.core.config import reset_config
from capital_cli.core.errors import ErrorCode, PreviewError, RiskLimitError, UpstreamError
from capital_cli.core.models import PreviewResult
from capital_cli.core.risk import get_risk_engine, reset_risk_engine
from capital_cli.core.state import get_state_store, reset_state_store
from capital_cli.services.trading import TradingService

PREVIEW_ID = "pv-reuse-1"

POSITION_REQUEST: dict[str, Any] = {"epic": "GOLD", "direction": "BUY", "size": 1.0}
WORKING_ORDER_REQUEST: dict[str, Any] = {
    "epic": "GOLD",
    "direction": "BUY",
    "size": 1.0,
    "type": "LIMIT",
    "level": 1900.0,
}

ALREADY_EXECUTED = (
    f"Preview {PREVIEW_ID} was already executed (deal reference o_ref1). "
    "Create a new preview to trade again."
)
OUTCOME_UNKNOWN = (
    f"Preview {PREVIEW_ID} was already submitted and its outcome is unknown. "
    "Check open positions and orders before creating a new preview."
)


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    """Scripted broker: each POST consumes the next outcome (payload or exception)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.post_outcomes: list[dict[str, Any] | BaseException] = []
        self.default_post: dict[str, Any] = {"dealReference": "o_ref1"}
        self.open_positions: list[dict[str, Any]] = []
        self.yield_in_post = False

    async def get(self, path: str, **kw: Any) -> _FakeResp:
        self.calls.append(("GET", path))
        return _FakeResp({"positions": list(self.open_positions)})

    async def post(self, path: str, **kw: Any) -> _FakeResp:
        self.calls.append(("POST", path))
        if self.yield_in_post:
            await asyncio.sleep(0)
        outcome = self.post_outcomes.pop(0) if self.post_outcomes else self.default_post
        if isinstance(outcome, BaseException):
            raise outcome
        return _FakeResp(dict(outcome))

    @property
    def posts(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[0] == "POST"]


class _FakeSession:
    account_id = "ACC1"

    async def ensure_logged_in(self) -> None:
        return None


ExecuteFn = Callable[[TradingService, str], Awaitable[dict[str, Any]]]


async def _exec_position(svc: TradingService, preview_id: str) -> dict[str, Any]:
    return await svc.execute_position(preview_id, confirm=True, wait=False)


async def _exec_order(svc: TradingService, preview_id: str) -> dict[str, Any]:
    return await svc.execute_working_order(preview_id, confirm=True, wait=False)


class _Case:
    def __init__(
        self, execute: ExecuteFn, post_path: str, gets_positions: bool, request: dict[str, Any]
    ) -> None:
        self.execute = execute
        self.post_path = post_path
        self.gets_positions = gets_positions
        self.request = request


POSITION = _Case(_exec_position, "/positions", True, POSITION_REQUEST)
WORKING_ORDER = _Case(_exec_order, "/workingorders", False, WORKING_ORDER_REQUEST)
BOTH = pytest.mark.parametrize("case", [POSITION, WORKING_ORDER], ids=["position", "order"])


def _reset_singletons() -> None:
    reset_config()
    reset_state_store()
    reset_risk_engine()


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, audit_file: Path
) -> Iterator[_FakeClient]:
    monkeypatch.setenv("CAPCTL_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CAP_ALLOW_TRADING", "true")
    monkeypatch.setenv("CAP_ALLOWED_EPICS", "GOLD")
    monkeypatch.setenv("CAP_AUDIT_LOG", str(audit_file))
    monkeypatch.delenv("CAP_PREVIEW_REUSE", raising=False)
    fake = _FakeClient()
    session = _FakeSession()
    # Patch where both the service and the RiskEngine look the client up.
    monkeypatch.setattr("capital_cli.services.trading.get_client", lambda: fake)
    monkeypatch.setattr("capital_cli.core.risk.get_client", lambda: fake)
    monkeypatch.setattr("capital_cli.services.trading.get_session_manager", lambda: session)
    _reset_singletons()
    yield fake
    _reset_singletons()


def _seed(request: dict[str, Any], preview_id: str = PREVIEW_ID) -> PreviewResult:
    preview = PreviewResult(
        preview_id=preview_id,
        normalized_request=dict(request),
        checks=[],
        all_checks_passed=True,
    )
    get_state_store().save_preview(preview)
    return preview


def _stored(preview_id: str = PREVIEW_ID) -> PreviewResult:
    record = get_state_store().load_preview(preview_id)
    assert record is not None
    return record


def _order_count() -> int:
    today = datetime.now(timezone.utc).date().isoformat()
    return get_state_store().get_order_count(today)


def _audit_lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _assert_posts(client: _FakeClient, case: _Case, n: int) -> None:
    assert client.posts == [("POST", case.post_path)] * n


# ----- 1. block: a successful execute cannot be repeated -----


@BOTH
async def test_block_repeat_after_success_is_refused(
    client: _FakeClient, audit_file: Path, case: _Case
) -> None:
    _seed(case.request)
    svc = TradingService()
    out = await case.execute(svc, PREVIEW_ID)
    assert out["dealReference"] == "o_ref1"

    with pytest.raises(PreviewError) as exc_info:
        await case.execute(svc, PREVIEW_ID)
    assert exc_info.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert exc_info.value.message == ALREADY_EXECUTED

    _assert_posts(client, case, 1)
    assert _order_count() == 1
    assert len(_audit_lines(audit_file)) == 1
    stored = _stored()
    assert stored.executed_at is not None
    assert stored.deal_reference == "o_ref1"


# ----- 2. block: the claim survives a fresh process -----


@BOTH
async def test_block_repeat_from_fresh_process_is_refused(
    client: _FakeClient, audit_file: Path, case: _Case
) -> None:
    _seed(case.request)
    await case.execute(TradingService(), PREVIEW_ID)

    reset_risk_engine()
    reset_state_store()

    with pytest.raises(PreviewError) as exc_info:
        await case.execute(TradingService(), PREVIEW_ID)
    assert exc_info.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert exc_info.value.message == ALREADY_EXECUTED
    _assert_posts(client, case, 1)
    assert _order_count() == 1
    assert len(_audit_lines(audit_file)) == 1


# ----- 3. block: a definite 4xx rejection releases the claim -----


@BOTH
async def test_block_4xx_rejection_releases_claim_for_retry(
    client: _FakeClient, audit_file: Path, case: _Case
) -> None:
    _seed(case.request)
    rejection = UpstreamError("HTTP 400: error.invalid.stoploss", status_code=400)
    client.post_outcomes = [rejection]
    svc = TradingService()

    with pytest.raises(UpstreamError) as exc_info:
        await case.execute(svc, PREVIEW_ID)
    assert exc_info.value is rejection
    assert _stored().executed_at is None

    out = await case.execute(svc, PREVIEW_ID)
    assert out["dealReference"] == "o_ref1"
    _assert_posts(client, case, 2)
    assert _order_count() == 1
    assert len(_audit_lines(audit_file)) == 1


# ----- 4/5. block: an ambiguous failure keeps the claim -----


@BOTH
async def test_block_timeout_keeps_claim(
    client: _FakeClient, audit_file: Path, case: _Case
) -> None:
    _seed(case.request)
    timeout = UpstreamError("Request failed after 3 attempts: timed out")
    client.post_outcomes = [timeout]
    svc = TradingService()

    with pytest.raises(UpstreamError) as exc_info:
        await case.execute(svc, PREVIEW_ID)
    assert exc_info.value is timeout

    with pytest.raises(PreviewError) as refused:
        await case.execute(svc, PREVIEW_ID)
    assert refused.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert refused.value.message == OUTCOME_UNKNOWN
    _assert_posts(client, case, 1)
    assert _order_count() == 1  # it may have landed
    assert _audit_lines(audit_file) == []


async def test_block_5xx_keeps_claim(client: _FakeClient, audit_file: Path) -> None:
    case = POSITION
    _seed(case.request)
    bad_gateway = UpstreamError("HTTP 502: Bad Gateway", status_code=502)
    client.post_outcomes = [bad_gateway]
    svc = TradingService()

    with pytest.raises(UpstreamError) as exc_info:
        await case.execute(svc, PREVIEW_ID)
    assert exc_info.value is bad_gateway

    with pytest.raises(PreviewError) as refused:
        await case.execute(svc, PREVIEW_ID)
    assert refused.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert refused.value.message == OUTCOME_UNKNOWN
    _assert_posts(client, case, 1)
    assert _order_count() == 1  # it may have landed
    assert _audit_lines(audit_file) == []


# ----- 6. block: a response without a deal reference -----


async def test_block_response_without_deal_reference_refuses_repeat(
    client: _FakeClient,
) -> None:
    case = POSITION
    _seed(case.request)
    client.post_outcomes = [{}]
    svc = TradingService()
    await case.execute(svc, PREVIEW_ID)

    with pytest.raises(PreviewError) as refused:
        await case.execute(svc, PREVIEW_ID)
    assert refused.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert refused.value.message == OUTCOME_UNKNOWN
    _assert_posts(client, case, 1)


# ----- 7. allow: today's behaviour, no claim written -----


@BOTH
async def test_allow_mode_permits_repeat(
    client: _FakeClient, audit_file: Path, monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    monkeypatch.setenv("CAP_PREVIEW_REUSE", "allow")
    _reset_singletons()
    _seed(case.request)
    svc = TradingService()

    await case.execute(svc, PREVIEW_ID)
    await case.execute(svc, PREVIEW_ID)

    _assert_posts(client, case, 2)
    assert _order_count() == 2
    assert len(_audit_lines(audit_file)) == 2
    assert _stored().executed_at is None


# ----- 8. ask behaves like block -----


async def test_ask_mode_refuses_repeat_like_block(
    client: _FakeClient, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAP_PREVIEW_REUSE", "ask")
    _reset_singletons()
    case = POSITION
    _seed(case.request)
    svc = TradingService()
    await case.execute(svc, PREVIEW_ID)

    with pytest.raises(PreviewError) as refused:
        await case.execute(svc, PREVIEW_ID)
    assert refused.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert refused.value.message == ALREADY_EXECUTED
    _assert_posts(client, case, 1)
    assert _order_count() == 1
    assert len(_audit_lines(audit_file)) == 1


# ----- 9. expiry still wins over "already used" -----


async def test_expired_used_preview_raises_expired(client: _FakeClient) -> None:
    case = POSITION
    _seed(case.request)
    await case.execute(TradingService(), PREVIEW_ID)

    used = _stored()
    assert used.executed_at is not None
    get_state_store().save_preview(
        used.model_copy(update={"created_at": datetime.now(timezone.utc) - timedelta(minutes=10)})
    )
    reset_risk_engine()

    with pytest.raises(PreviewError) as exc_info:
        await case.execute(TradingService(), PREVIEW_ID)
    assert exc_info.value.code == ErrorCode.PREVIEW_EXPIRED
    _assert_posts(client, case, 1)


# ----- 10. the open-position limit runs before the claim -----


async def test_open_position_limit_refusal_leaves_preview_unclaimed(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAP_MAX_OPEN_POSITIONS", "1")
    _reset_singletons()
    client.open_positions = [{"position": {"dealId": "D1"}}]
    _seed(POSITION_REQUEST)

    with pytest.raises(RiskLimitError):
        await _exec_position(TradingService(), PREVIEW_ID)
    assert _stored().executed_at is None
    assert client.posts == []


# ----- 11. two concurrent executes of one preview -----


async def test_concurrent_executes_submit_one_order(client: _FakeClient) -> None:
    client.yield_in_post = True
    _seed(POSITION_REQUEST)
    svc = TradingService()

    results = await asyncio.gather(
        _exec_position(svc, PREVIEW_ID),
        _exec_position(svc, PREVIEW_ID),
        return_exceptions=True,
    )

    successes = [r for r in results if isinstance(r, dict)]
    refusals = [r for r in results if isinstance(r, PreviewError)]
    assert len(successes) == 1
    assert len(refusals) == 1
    assert refusals[0].code == ErrorCode.PREVIEW_ALREADY_USED
    assert client.posts == [("POST", "/positions")]
    # The engine singleton is the one the service used.
    assert get_risk_engine().get_preview(PREVIEW_ID).executed_at is not None


# ----- cancellation is ambiguous: the claim is kept -----


async def test_cancelled_post_keeps_claim(client: _FakeClient) -> None:
    _seed(POSITION_REQUEST)
    client.post_outcomes = [asyncio.CancelledError()]
    svc = TradingService()

    with pytest.raises(asyncio.CancelledError):
        await _exec_position(svc, PREVIEW_ID)
    assert _stored().executed_at is not None

    with pytest.raises(PreviewError) as refused:
        await _exec_position(svc, PREVIEW_ID)
    assert refused.value.code == ErrorCode.PREVIEW_ALREADY_USED
    assert refused.value.message == OUTCOME_UNKNOWN
    assert client.posts == [("POST", "/positions")]
