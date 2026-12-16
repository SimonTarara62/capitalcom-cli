"""Once a request that changes something was sent, no later error may hide that.

Uses the scripted broker of ``test_order_account``: the real session manager, HTTP client,
risk engine, state file and trading service; only the broker's answers are made up.
"""
# ruff: noqa: F811 - pytest fixtures imported from the module that owns the scripted broker

from __future__ import annotations

import asyncio
import functools
import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from capital_cli.core.config import PreviewReuse
from capital_cli.core.errors import CapitalCLIError, ErrorCode, PreviewError, UpstreamError
from tests.services.test_order_account import (
    AMEND,
    AMEND_ORDER,
    CLOSE,
    CONFIRM,
    LOGIN,
    ORDER,
    POSITIONS,
    _finish,
    _idle,
    on_b,  # noqa: F401
    setup,  # noqa: F401
)
from tests.test_session_relogin import _Http

WORKING_ORDER = ("POST", "/workingorders")
CANCEL = ("DELETE", "/workingorders/D1")
EXECUTES = [ORDER, WORKING_ORDER]
CHANGES = [*EXECUTES, CLOSE, CANCEL, AMEND, AMEND_ORDER]
every_change = pytest.mark.parametrize("change", CHANGES, ids=lambda c: f"{c[0]}{c[1]}")
every_execute = pytest.mark.parametrize("change", EXECUTES, ids=lambda c: c[1])


class _Unreadable(_Http):
    def json(self) -> Any:
        return json.loads("<html>")


def _allow_or_block(setup, monkeypatch, reuse: str) -> None:
    monkeypatch.setattr(setup.risk.config, "cap_preview_reuse", PreviewReuse(reuse))


@pytest.fixture(autouse=True)
def _no_initial_delay(monkeypatch):
    from capital_cli.services import confirmations

    poll = functools.partial(confirmations.poll_until, initial_delay_ms=0)
    monkeypatch.setattr(confirmations, "poll_until", poll)


def _preview(setup, change: tuple[str, str]) -> str:
    order = {"type": "LIMIT", "level": 1900.0} if change == WORKING_ORDER else {}
    return setup.preview(**order)


def _send(setup, change: tuple[str, str], *, preview_id: str | None = None, wait: bool = True):
    trading, options = setup.trading, {"confirm": True, "wait": wait}
    if change in EXECUTES:
        preview_id = preview_id or _preview(setup, change)
        if change == ORDER:
            return trading.execute_position(preview_id, **options)
        return trading.execute_working_order(preview_id, **options)
    if change == CLOSE:
        return trading.close_position("D1", **options)
    if change == CANCEL:
        return trading.cancel_order("D1", **options)
    amend = trading.amend_position if change == AMEND else trading.amend_order
    return amend("D1", body={"stopLevel": 1.0}, **options)


def _answer(setup, call: tuple[str, str], outcome: Any) -> None:
    """Let the broker handle the next ``call`` and answer it with ``outcome``."""
    hold = setup.broker.hold(call)
    hold.outcome = outcome
    hold.release.set()


def _count(setup) -> int:
    return setup.risk.state.get_order_count(datetime.now(timezone.utc).date().isoformat())


def _audit(setup) -> list[dict[str, Any]]:
    if not setup.audit_file.exists():
        return []
    return [json.loads(line) for line in setup.audit_file.read_text().splitlines()]


def _assert_unconfirmed(result: Any, code: str) -> None:
    assert isinstance(result, dict), result
    confirmation = result["confirmation"]
    assert confirmation["status"] == "TIMEOUT"
    assert "was sent" in confirmation["message"]
    assert "before repeating" in confirmation["message"]
    assert confirmation["error"]["code"] == code
    assert result["active_account_id"] == "B"


# ----- an error while the confirmation is read -----


@pytest.mark.parametrize(
    "outcome, code",
    [
        (_Http(429, {"errorCode": "error.too-many.requests"}), ErrorCode.RATE_LIMITED),
        (_Http(500, {"errorCode": "error.internal"}), ErrorCode.UPSTREAM_ERROR),
        (_Unreadable(200), ErrorCode.INTERNAL_ERROR),
    ],
    ids=["rate_limit", "server_error", "unreadable"],
)
@every_change
async def test_error_in_the_confirmation_does_not_hide_the_request(on_b, change, outcome, code):
    _answer(on_b, CONFIRM, outcome)
    result = (await _finish(_send(on_b, change)))[0]

    _assert_unconfirmed(result, code)
    assert result["dealReference"] == "ref"
    assert on_b.broker.done == [(*change, "B")]
    assert [(line["deal_reference"], line["status"]) for line in _audit(on_b)] == [
        ("ref", "TIMEOUT")
    ]
    assert _count(on_b) == (change in EXECUTES)


@every_change
async def test_session_lost_after_the_request_does_not_hide_it(on_b, change):
    _answer(on_b, CONFIRM, _Http(401, {"errorCode": "error.invalid.session.token"}))
    login = on_b.broker.hold(LOGIN)
    login.refusal = _Http(429, {"errorCode": "error.too-many.requests"})
    login.release.set()
    result = (await _finish(_send(on_b, change)))[0]

    _assert_unconfirmed(result, result["confirmation"]["error"]["code"])
    assert result["dealReference"] == "ref"
    assert on_b.broker.done == [(*change, "B")]


async def test_reading_a_confirmation_alone_still_reports_its_error(on_b):
    from capital_cli.services.confirmations import wait_for_confirmation

    _answer(on_b, CONFIRM, _Http(404, {"errorCode": "error.not-found.dealReference"}))
    with pytest.raises(UpstreamError, match="not-found"):
        await wait_for_confirmation("ref", timeout_s=1)


# ----- an answer that cannot be read -----


@pytest.mark.parametrize("wait", [True, False])
@pytest.mark.parametrize("answer", [_Unreadable(200), _Http(200, ["x"])], ids=["html", "list"])
@every_change
async def test_unreadable_answer_does_not_hide_the_request(on_b, change, answer, wait):
    preview_id = _preview(on_b, change)
    _answer(on_b, change, answer)
    result = (await _finish(_send(on_b, change, preview_id=preview_id, wait=wait)))[0]

    _assert_unconfirmed(result, ErrorCode.UPSTREAM_ERROR)
    assert "dealReference" not in result
    assert CONFIRM not in on_b.broker.calls
    assert [line["status"] for line in _audit(on_b)] == ["TIMEOUT"]
    if change in EXECUTES:
        assert _count(on_b) == 1
        with pytest.raises(PreviewError) as refused:
            await _send(on_b, change, preview_id=preview_id)
        assert refused.value.code == ErrorCode.PREVIEW_ALREADY_USED


# ----- the state file and the daily order count -----


@every_change
async def test_state_file_failing_after_the_request_does_not_hide_it(on_b, change, monkeypatch):
    hold = on_b.broker.hold(change)
    task = asyncio.create_task(_send(on_b, change))
    await hold.arrived.wait()

    def locked() -> Any:
        raise CapitalCLIError(ErrorCode.INTERNAL_ERROR, "State file is locked: x.lock.")

    with monkeypatch.context() as patch:
        patch.setattr(on_b.risk.state, "_locked", locked)
        hold.release.set()
        result = (await _finish(task))[0]

    assert isinstance(result, dict), result
    assert result["dealReference"] == "ref"
    assert result["confirmation"]["status"] == "ACCEPTED"
    assert _count(on_b) == (change in EXECUTES)


@pytest.mark.parametrize("reuse", ["block", "allow"])
@every_execute
async def test_order_that_cannot_be_counted_is_not_sent(on_b, change, reuse, monkeypatch):
    _allow_or_block(on_b, monkeypatch, reuse)
    preview_id = _preview(on_b, change)

    def full(data: Any) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(on_b.risk.state, "_write", full)
        assert isinstance((await _finish(_send(on_b, change, preview_id=preview_id)))[0], OSError)
    assert on_b.broker.done == []

    # Nothing was used up.
    assert _count(on_b) == 0
    await _send(on_b, change, preview_id=preview_id)
    assert on_b.broker.done == [(*change, "B")]
    assert _count(on_b) == 1


@pytest.mark.parametrize("reuse", ["block", "allow"])
@pytest.mark.parametrize(
    "outcome, counted",
    [
        (_Http(400, {"errorCode": "error.invalid.stoploss"}), 0),
        (_Http(429, {"errorCode": "error.too-many.requests"}), 0),
        (_Http(502, {}), 1),
        (httpx.ReadTimeout("timed out"), 1),
        (httpx.ReadError("connection reset"), 1),
    ],
    ids=["refused", "rate_limit", "bad_gateway", "timeout", "dropped"],
)
@every_execute
async def test_only_a_refused_order_is_not_counted(
    on_b, change, outcome, counted, reuse, monkeypatch
):
    _allow_or_block(on_b, monkeypatch, reuse)
    await _send(on_b, change)
    _answer(on_b, change, outcome)
    assert isinstance((await _finish(_send(on_b, change)))[0], UpstreamError)
    assert _count(on_b) == 1 + counted


async def test_refused_order_is_taken_off_the_day_it_was_counted_on(on_b, monkeypatch):
    from capital_cli.core import risk

    class _Clock(datetime):
        today = datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls.today

    preview_id = on_b.preview()
    monkeypatch.setattr(risk, "datetime", _Clock)
    day = _Clock.today.date().isoformat()
    hold = on_b.broker.hold(ORDER)
    hold.outcome = _Http(400, {"errorCode": "error.invalid.stoploss"})
    task = asyncio.create_task(_send(on_b, ORDER, preview_id=preview_id))
    await hold.arrived.wait()
    assert on_b.risk.state.get_order_count(day) == 1

    # Midnight passes, and another process sends the first order of the new day.
    on_b.risk.state.increment_order_count("2100-01-01")
    hold.release.set()
    assert isinstance((await _finish(task))[0], UpstreamError)
    assert on_b.risk.state.get_order_count("2100-01-01") == 1


# ----- interrupted -----


@every_change
async def test_interrupted_wait_says_that_the_request_was_sent(on_b, change, caplog):
    confirm = on_b.broker.hold(CONFIRM)
    task = asyncio.create_task(_send(on_b, change))
    await confirm.arrived.wait()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "was sent" in caplog.text and "ref" in caplog.text
    assert [(line["deal_reference"], line["status"]) for line in _audit(on_b)] == [
        ("ref", "SUBMITTED")
    ]


@every_change
async def test_interrupted_request_says_that_it_may_have_been_processed(on_b, change, caplog):
    hold = on_b.broker.hold(change)
    task = asyncio.create_task(_send(on_b, change))
    await hold.arrived.wait()
    with caplog.at_level(logging.WARNING):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert "may have processed" in caplog.text


# ----- no clear answer -----


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.ReadTimeout("timed out"),
        httpx.ReadError("connection reset"),
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        _Http(502, {}),
    ],
    ids=["timeout", "dropped", "disconnected", "bad_gateway"],
)
@every_change
async def test_request_without_a_clear_answer_may_have_been_processed(on_b, change, outcome):
    _answer(on_b, change, outcome)
    error = (await _finish(_send(on_b, change)))[0]
    assert isinstance(error, UpstreamError), error
    assert error.code == ErrorCode.UPSTREAM_ERROR
    assert "may have processed" in error.message and "before repeating" in error.message


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.ConnectError("no route to host"),
        httpx.ConnectTimeout("timed out"),
        _Http(400, {"errorCode": "error.invalid.stoploss"}),
        _Http(429, {"errorCode": "error.too-many.requests"}),
    ],
    ids=["no_connection", "connect_timeout", "refused", "rate_limit"],
)
async def test_request_that_did_not_get_through_is_not_called_processed(on_b, outcome):
    _answer(on_b, CLOSE, outcome)
    error = (await _finish(_send(on_b, CLOSE)))[0]
    assert isinstance(error, UpstreamError), error
    assert "may have processed" not in error.message


async def test_reading_is_never_called_processed(on_b, caplog):
    _answer(on_b, POSITIONS, _Http(502, {}))
    error = (await _finish(on_b.trading.list_positions()))[0]
    assert isinstance(error, UpstreamError)
    assert "processed" not in error.message

    on_b.broker.hold(POSITIONS)
    task = asyncio.create_task(on_b.trading.list_positions())
    await _idle()
    task.cancel()
    assert isinstance((await _finish(task))[0], asyncio.CancelledError)
    assert "processed" not in caplog.text
