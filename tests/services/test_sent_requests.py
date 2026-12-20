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
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from capital_cli.core.config import PreviewReuse
from capital_cli.core.errors import CapitalCLIError, ErrorCode, PreviewError, UpstreamError
from capital_cli.core.models import PreviewResult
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
        (_Http(200, ["x"]), ErrorCode.INTERNAL_ERROR),
        (httpx.DecodingError("incorrect header check"), ErrorCode.INTERNAL_ERROR),
    ],
    ids=["rate_limit", "server_error", "unreadable", "list", "encoding"],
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

    _assert_unconfirmed(result, ErrorCode.RATE_LIMITED)
    assert result["dealReference"] == "ref"
    assert on_b.broker.done == [(*change, "B")]


async def test_rate_limited_confirmation_does_not_ask_to_send_the_request_again(on_b, caplog):
    _answer(on_b, CONFIRM, _Http(429, {"errorCode": "error.too-many.requests"}))
    confirmation = (await _send(on_b, ORDER))["confirmation"]
    for text in (confirmation["error"]["message"], caplog.text):
        assert "rate limit" in text and "again" not in text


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


@pytest.mark.parametrize("wait", [True, False])
@pytest.mark.parametrize(
    "answer",
    [{}, {"dealReference": None}, {"dealReference": ""}, {"errorCode": "error.unknown"}],
    ids=["empty", "null", "blank", "error_code"],
)
@every_change
async def test_answer_without_a_deal_reference_is_unconfirmed(on_b, change, answer, wait):
    _answer(on_b, change, _Http(200, answer))
    result = (await _finish(_send(on_b, change, wait=wait)))[0]

    _assert_unconfirmed(result, ErrorCode.UPSTREAM_ERROR)
    assert {key: result[key] for key in answer} == answer
    assert on_b.broker.done == [(*change, "B")]
    assert [line["status"] for line in _audit(on_b)] == ["TIMEOUT"]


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


@pytest.mark.parametrize("damaged", [b"[]", b'{"previews": null}', b"\xff"])
@every_execute
async def test_state_file_damaged_after_the_order_does_not_hide_it(on_b, change, damaged):
    hold = on_b.broker.hold(change)
    task = asyncio.create_task(_send(on_b, change))
    await hold.arrived.wait()
    on_b.risk.state.path.write_bytes(damaged)
    hold.release.set()
    result = (await _finish(task))[0]

    assert isinstance(result, dict), result
    assert result["dealReference"] == "ref"
    assert [line["deal_reference"] for line in _audit(on_b)] == ["ref"]


@every_execute
async def test_refusal_is_reported_when_the_claim_cannot_be_undone(on_b, change):
    hold = on_b.broker.hold(change)
    hold.outcome = _Http(400, {"errorCode": "error.invalid.stoploss"})
    task = asyncio.create_task(_send(on_b, change))
    await hold.arrived.wait()
    on_b.risk.state.path.write_bytes(b"[]")
    hold.release.set()
    with pytest.raises(UpstreamError, match="invalid.stoploss"):
        await task


@pytest.mark.parametrize("refused", [False, True], ids=["accepted", "refused"])
@every_execute
async def test_claim_and_count_are_one_write(on_b, change, refused, monkeypatch):
    preview_id, seen = _preview(on_b, change), []
    write = on_b.risk.state._write

    def record(data: Any) -> None:
        claimed = data["previews"][preview_id]["executed_at"] is not None
        seen.append((claimed, data.get("order_counter", {}).get("count", 0)))
        write(data)

    monkeypatch.setattr(on_b.risk.state, "_write", record)
    if refused:
        _answer(on_b, change, _Http(400, {"errorCode": "error.invalid.stoploss"}))
    await _finish(_send(on_b, change, preview_id=preview_id))
    assert (True, 1) in seen and (True, 0) not in seen and (False, 1) not in seen
    assert seen[-1] == ((False, 0) if refused else (True, 1))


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
        (_Http(503, {"errorCode": "error.too-many.requests"}), 1),
        (httpx.ReadTimeout("timed out"), 1),
        (httpx.ReadError("connection reset"), 1),
    ],
    ids=["refused", "rate_limit", "bad_gateway", "rate_limit_5xx", "timeout", "dropped"],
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


async def test_refused_order_is_taken_off_the_day_it_was_counted_on(on_b):
    preview_id = on_b.preview()
    day = datetime.now(timezone.utc).date().isoformat()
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


async def test_refused_order_does_not_uncount_another_one_of_the_same_preview(on_b, monkeypatch):
    """Only with previews that may be reused: one refused, one accepted the next day."""
    from capital_cli.core import risk

    class _Clock(datetime):
        current = datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls.current

    _allow_or_block(on_b, monkeypatch, "allow")
    preview_id = on_b.preview()
    monkeypatch.setattr(risk, "datetime", _Clock)
    hold = on_b.broker.hold(ORDER)
    hold.outcome = _Http(400, {"errorCode": "error.invalid.stoploss"})
    refused = asyncio.create_task(_send(on_b, ORDER, preview_id=preview_id))
    await hold.arrived.wait()

    _Clock.current += timedelta(days=1)
    monkeypatch.setattr(PreviewResult, "is_expired", lambda *_: False)
    await _send(on_b, ORDER, preview_id=preview_id)
    hold.release.set()
    assert isinstance((await _finish(refused))[0], UpstreamError)
    assert on_b.risk.state.get_order_count(_Clock.current.date().isoformat()) == 1


# ----- interrupted -----


@every_change
async def test_interrupted_wait_says_that_the_request_was_sent(on_b, change, caplog):
    confirm = on_b.broker.hold(CONFIRM)
    task = asyncio.create_task(_send(on_b, change))
    await confirm.arrived.wait()
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "was sent (deal reference ref)" in caplog.text
    assert [(line["deal_reference"], line["status"]) for line in _audit(on_b)] == [
        ("ref", "SUBMITTED")
    ]


class _Interrupted(BaseException):
    """Ctrl-C as Python 3.10 raises it: at once, wherever the program is."""


@pytest.mark.parametrize("wait", [True, False])
@pytest.mark.parametrize("at_once", [True, False], ids=["raised", "cancelled"])
@every_execute
async def test_interrupted_while_the_order_is_recorded_says_that_it_was_sent(
    on_b, change, at_once, wait, monkeypatch, caplog
):
    def interrupted(*_: Any) -> None:
        if at_once:
            raise _Interrupted
        task.cancel()

    monkeypatch.setattr(on_b.risk.state, "set_preview_deal_reference", interrupted)
    task = asyncio.create_task(_send(on_b, change, wait=wait))
    with caplog.at_level(logging.ERROR):
        with pytest.raises(_Interrupted if at_once else asyncio.CancelledError):
            await task
    assert "was sent (deal reference ref)" in caplog.text
    assert [line["deal_reference"] for line in _audit(on_b)] == ["ref"]


@pytest.mark.parametrize("resent", [False, True], ids=["first", "after_401"])
@every_change
async def test_interrupted_request_says_that_it_may_have_been_processed(
    on_b, change, resent, caplog
):
    hold = on_b.broker.hold(change)
    task = asyncio.create_task(_send(on_b, change))
    await hold.arrived.wait()
    if resent:
        hold.refusal = _Http(401, {"errorCode": "error.invalid.session.token"})
        again = on_b.broker.hold(change)
        hold.release.set()
        await again.arrived.wait()
    with caplog.at_level(logging.ERROR):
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
        httpx.DecodingError("incorrect header check"),
        _Http(500, {"errorCode": "error.internal"}),
        _Http(502, {}),
    ],
    ids=["timeout", "dropped", "disconnected", "encoding", "server_error", "bad_gateway"],
)
@pytest.mark.parametrize("resent", [False, True], ids=["first", "after_401"])
@every_change
async def test_request_without_a_clear_answer_may_have_been_processed(
    on_b, change, outcome, resent
):
    if resent:
        hold = on_b.broker.hold(change)
        hold.refusal = _Http(401, {"errorCode": "error.invalid.session.token"})
        task = asyncio.create_task(_send(on_b, change))
        await hold.arrived.wait()
        hold.release.set()
    else:
        task = _send(on_b, change)
    _answer(on_b, change, outcome)
    error = (await _finish(task))[0]
    assert on_b.broker.calls.count(change) == 1 + resent
    assert isinstance(error, UpstreamError), error
    assert error.code == ErrorCode.UPSTREAM_ERROR
    assert "may have processed" in error.message and "before repeating" in error.message


@pytest.mark.parametrize("status", [500, 503])
@pytest.mark.parametrize("resent", [False, True], ids=["first", "after_401"])
@every_change
async def test_a_5xx_rate_limit_may_have_been_processed(on_b, change, status, resent):
    """Only a 4xx is a refusal: the rate-limit code in a 5xx body does not make it one."""
    if resent:
        hold = on_b.broker.hold(change)
        hold.refusal = _Http(401, {"errorCode": "error.invalid.session.token"})
        task = asyncio.create_task(_send(on_b, change))
        await hold.arrived.wait()
        hold.release.set()
    else:
        task = _send(on_b, change)
    _answer(on_b, change, _Http(status, {"errorCode": "error.too-many.requests"}))
    error = (await _finish(task))[0]
    assert on_b.broker.calls.count(change) == 1 + resent
    assert isinstance(error, UpstreamError), error
    assert error.code == ErrorCode.RATE_LIMITED
    assert error.message.endswith(
        "The broker may have processed this request: check the current state before repeating it."
    )


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.ConnectError("no route to host"),
        httpx.ConnectTimeout("timed out"),
        httpx.PoolTimeout("timed out"),
        httpx.ProxyError("407 Proxy Authentication Required"),
        _Http(400, {"errorCode": "error.invalid.stoploss"}),
        _Http(429, {"errorCode": "error.too-many.requests"}),
    ],
    ids=[
        "no_connection",
        "connect_timeout",
        "no_free_connection",
        "proxy",
        "refused",
        "rate_limit",
    ],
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
