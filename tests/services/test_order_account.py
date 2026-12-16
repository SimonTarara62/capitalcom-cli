"""A request that changes something goes out only on the account it was made for.

Real SessionManager, CapitalClient, RiskEngine and TradingService against a scripted
broker that books a request on the account its session is on when it is processed. Events,
not delays, decide what overlaps, so the tests do not depend on timing or the platform.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from capital_cli.core import session as session_mod
from capital_cli.core.errors import CapitalCLIError, ErrorCode
from capital_cli.core.models import PreviewResult
from tests.test_session_account_reapply import _env
from tests.test_session_relogin import _Http

ORDER = ("POST", "/positions")
POSITIONS = ("GET", "/positions")
CONFIRM = ("GET", "/confirms/ref")
CLOSE = ("DELETE", "/positions/D1")
POSITION = ("GET", "/positions/D1")
AMEND = ("PUT", "/positions/D1")
LOGIN = ("POST", "/session")
SWITCH = ("PUT", "/session")


class _Hold:
    """Stops one request before the broker handles it and, if asked, before it is answered."""

    def __init__(self) -> None:
        self.arrived = asyncio.Event()
        self.release = asyncio.Event()
        self.handled = asyncio.Event()
        self.answer = asyncio.Event()
        self.answer.set()  # clear it to hold the answer back as well


class _Broker:
    def __init__(self) -> None:
        self.sessions: dict[str, str] = {}  # CST -> account
        self.calls: list[tuple[str, str]] = []  # in order of arrival
        self.done: list[tuple[str, str, str]] = []  # changes made: method, path, account
        self._holds: dict[tuple[str, str], _Hold] = {}
        self._logins = 0

    def hold(self, call: tuple[str, str]) -> _Hold:
        """Keep the next ``call`` on its way until it is released."""
        self._holds[call] = _Hold()
        return self._holds[call]

    async def request(
        self, *, method: str, url: str, json: Any = None, headers: Any = None, **_: Any
    ) -> _Http:
        call = (method, url)
        self.calls.append(call)
        known = (headers or {}).get("CST") in self.sessions  # judged when it was sent
        hold = self._holds.pop(call, None)
        if hold is not None:
            hold.arrived.set()
            await hold.release.wait()
        else:
            await asyncio.sleep(0)
        response = self._handle(call, json, (headers or {}).get("CST") if known else None)
        if hold is not None:
            hold.handled.set()
            await hold.answer.wait()
        return response

    def _handle(self, call: tuple[str, str], json: Any, cst: str | None) -> _Http:
        method, url = call
        if call == LOGIN:
            self._logins += 1
            self.sessions[f"cst{self._logins}"] = "A"
            return _Http(
                200,
                {"currentAccountId": "A"},
                {"CST": f"cst{self._logins}", "X-SECURITY-TOKEN": "x"},
            )
        if cst is None:
            return _Http(401, {"errorCode": "error.invalid.session.token"})
        if call == SWITCH:
            if self.sessions[cst] == json["accountId"]:
                return _Http(400, {"errorCode": "error.not-different.accountId"})
            self.sessions[cst] = json["accountId"]
            return _Http(200, {})
        if call == ("GET", "/session"):
            return _Http(200, {"accountId": self.sessions[cst]})
        if call == POSITIONS:
            return _Http(200, {"positions": []})
        if call == POSITION:
            return _Http(200, {"position": {"dealId": "D1", "direction": "BUY", "size": 1}})
        if call == CONFIRM:
            return _Http(200, {"dealStatus": "ACCEPTED"})
        if method != "GET":
            self.done.append((method, url, self.sessions[cst]))
            return _Http(200, {"dealReference": "ref"})
        raise AssertionError(f"unexpected request {call}")


class _Setup:
    def __init__(self, manager, client, broker, risk, trading, audit_file) -> None:
        self.manager, self.client, self.broker = manager, client, broker
        self.risk, self.trading, self.audit_file = risk, trading, audit_file

    def preview(self) -> str:
        preview = PreviewResult(
            normalized_request={"epic": "GOLD", "direction": "BUY", "size": 1.0},
            checks=[],
            all_checks_passed=True,
            account_id="B",
        )
        self.risk.state.save_preview(preview)
        return preview.preview_id

    def execute(self, preview_id: str, *, wait: bool = False):
        return self.trading.execute_position(preview_id, confirm=True, wait=wait)


@pytest.fixture
async def on_b(monkeypatch, tmp_path):
    """Logged in, account B selected; trading is on for this in-memory config only."""
    from capital_cli.core.config import get_config
    from capital_cli.core.http_client import get_client
    from capital_cli.core.rate_limit import reset_rate_limiter
    from capital_cli.core.risk import get_risk_engine, reset_risk_engine
    from capital_cli.services.trading import TradingService

    _env(monkeypatch, tmp_path)
    audit_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("CAP_AUDIT_LOG", str(audit_file))
    from capital_cli.core.config import reset_config

    reset_config()
    get_config().cap_allow_trading = True
    reset_rate_limiter()
    reset_risk_engine()
    broker = _Broker()
    client = get_client()
    monkeypatch.setattr(client._get_client(), "request", broker.request)

    async def unlimited(timeout=None):
        return True

    for name in ("acquire_global", "acquire_trading", "acquire_session"):
        monkeypatch.setattr(client.rate_limiter, name, unlimited)
    manager = session_mod.get_session_manager()
    await manager.login()
    await manager.switch_account("B")
    broker.calls.clear()
    yield _Setup(manager, client, broker, get_risk_engine(), TradingService(), audit_file)
    session_mod.reset_session_manager()
    reset_risk_engine()


async def _idle() -> None:
    """Let every task run until it waits for the broker or for another task."""
    for _ in range(50):
        await asyncio.sleep(0)


async def _finish(*tasks) -> list[Any]:
    return await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=5)


def _assert_refused(result: Any) -> None:
    assert isinstance(result, CapitalCLIError), result
    assert result.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert "account B" in result.message and "now A" in result.message
    assert "did not process" in result.message


async def test_switch_between_the_check_and_the_order_refuses_the_order(on_b):
    positions = on_b.broker.hold(POSITIONS)
    preview_id = on_b.preview()
    order = asyncio.create_task(on_b.execute(preview_id))
    await positions.arrived.wait()
    await on_b.manager.switch_account("A")
    positions.release.set()

    _assert_refused((await _finish(order))[0])
    assert ORDER not in on_b.broker.calls

    # The preview was not used up: back on B it can be executed.
    await on_b.manager.switch_account("B")
    await on_b.execute(preview_id)
    assert on_b.broker.done == [(*ORDER, "B")]


async def test_order_made_during_a_switch_waits_for_it_and_is_refused(on_b):
    switching = on_b.broker.hold(SWITCH)
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await switching.arrived.wait()
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await _idle()
    assert ORDER not in on_b.broker.calls
    switching.release.set()

    _assert_refused((await _finish(order, switch))[0])
    assert ORDER not in on_b.broker.calls


async def test_failed_switch_lets_the_waiting_order_through(on_b, monkeypatch):
    switching = on_b.broker.hold(SWITCH)
    switch = asyncio.create_task(on_b.manager.switch_account("B"))  # refused: already active
    await switching.arrived.wait()
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    switching.release.set()
    await _finish(order, switch)

    assert on_b.broker.done == [(*ORDER, "B")]


async def test_switch_waits_for_an_order_on_its_way(on_b):
    sending = on_b.broker.hold(ORDER)
    order = asyncio.create_task(on_b.execute(on_b.preview()))
    await sending.arrived.wait()
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await _idle()
    assert SWITCH not in on_b.broker.calls
    sending.release.set()
    result, _ = await _finish(order, switch)

    assert on_b.broker.done == [(*ORDER, "B")]
    assert result["active_account_id"] == "B"
    assert on_b.manager.account_id == "A"


async def test_result_and_audit_name_the_account_the_order_was_sent_on(on_b):
    confirming = on_b.broker.hold(CONFIRM)
    order = asyncio.create_task(on_b.execute(on_b.preview(), wait=True))
    await confirming.arrived.wait()
    await on_b.manager.switch_account("A")  # does not wait for the confirmation
    confirming.release.set()
    result = (await _finish(order))[0]

    assert result["active_account_id"] == "B"
    assert [json.loads(line)["account"] for line in on_b.audit_file.read_text().splitlines()] == [
        "B"
    ]


async def test_order_rejected_with_401_is_not_repeated_on_another_account(on_b):
    # The 401 arrives only after another request renewed the session; then the account changes.
    await on_b.manager.switch_account("A")  # where a new session starts: no switch to wait for
    on_b.broker.sessions.clear()
    sending = on_b.broker.hold(ORDER)
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await sending.arrived.wait()
    await on_b.client.get("/positions")  # renews the session
    switch = asyncio.create_task(on_b.manager.switch_account("B"))
    await _idle()
    sending.release.set()
    result, _ = await _finish(order, switch)

    assert isinstance(result, CapitalCLIError), result
    assert result.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert on_b.broker.done == []
    assert on_b.manager.account_id == "B"


async def test_switch_during_the_check_before_a_repeat_refuses_the_repeat(on_b):
    # After a 401 the session is renewed and read back as B; then the account is switched.
    on_b.broker.sessions.clear()
    reading_back = on_b.broker.hold(("GET", "/session"))
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await reading_back.arrived.wait()
    switching = on_b.broker.hold(SWITCH)
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await switching.arrived.wait()
    reading_back.release.set()
    await _idle()
    switching.release.set()
    result, _ = await _finish(order, switch)

    _assert_refused(result)
    assert on_b.broker.done == []


async def test_amend_is_refused_when_the_account_changed_after_the_read(on_b):
    reading = on_b.broker.hold(POSITION)
    amend = asyncio.create_task(
        on_b.trading.amend_position("D1", body={"stopLevel": 1.0}, confirm=True, wait=False)
    )
    await reading.arrived.wait()
    await on_b.manager.switch_account("A")
    reading.release.set()

    _assert_refused((await _finish(amend))[0])
    assert AMEND not in on_b.broker.calls


async def test_close_made_during_a_switch_is_refused(on_b):
    switching = on_b.broker.hold(SWITCH)
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await switching.arrived.wait()
    close = asyncio.create_task(on_b.trading.close_position("D1", confirm=True, wait=False))
    await _idle()
    switching.release.set()

    _assert_refused((await _finish(close, switch))[0])
    assert CLOSE not in on_b.broker.calls


async def test_close_made_while_a_login_selects_the_account_goes_out_on_it(on_b):
    # A new session starts on A, the broker's default, and is then switched to B.
    selecting = on_b.broker.hold(SWITCH)
    login = asyncio.create_task(on_b.manager.login(force=True))
    await selecting.arrived.wait()
    assert on_b.manager.account_id == "B"  # A is never presented as the active account
    close = asyncio.create_task(on_b.trading.close_position("D1", confirm=True, wait=False))
    await _idle()
    selecting.release.set()
    result, _ = await _finish(close, login)

    assert result["active_account_id"] == "B"
    assert on_b.broker.done == [(*CLOSE, "B")]


async def test_explicit_switch_waits_for_a_login(on_b):
    # Sent on the old session it would be lost, while capctl believed it was on A.
    logging_in = on_b.broker.hold(LOGIN)
    login = asyncio.create_task(on_b.manager.login(force=True))
    await logging_in.arrived.wait()
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await _idle()
    assert SWITCH not in on_b.broker.calls
    logging_in.release.set()
    await _finish(login, switch)

    assert on_b.manager.account_id == "A"
    assert on_b.broker.sessions[on_b.client.session_tokens.cst] == "A"


async def test_listener_may_use_the_session_after_a_switch(on_b):
    async def listener() -> None:
        await on_b.client.get("/positions")

    on_b.manager.add_account_switch_listener(listener)
    await asyncio.wait_for(on_b.manager.switch_account("A"), timeout=5)
    assert POSITIONS in on_b.broker.calls


async def test_orders_a_login_and_a_switch_at_once_do_not_block_each_other(on_b):
    on_b.broker.sessions.clear()
    results = await _finish(
        on_b.client.post("/positions", json={"epic": "ONE"}),
        on_b.client.post("/positions", json={"epic": "TWO"}),
        on_b.manager.login(force=True),
        on_b.manager.switch_account("A"),
        on_b.client.get("/positions"),
    )

    assert not any(isinstance(r, asyncio.TimeoutError) for r in results)
    assert {account for *_, account in on_b.broker.done} <= {"B"}
    cst = on_b.client.session_tokens.cst
    assert on_b.broker.sessions[cst] == on_b.manager.account_id


async def test_switch_during_a_relogin_is_not_undone(on_b):
    # The active account is B without a remembered selection, so a new session starts on A
    # and the re-login selects B again. The switch to C has to come after all of that.
    on_b.manager.selected_account_id = None
    on_b.broker.sessions.clear()
    logging_in = on_b.broker.hold(LOGIN)
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await logging_in.arrived.wait()
    switch = asyncio.create_task(on_b.manager.switch_account("C"))
    await _idle()
    logging_in.release.set()
    await _finish(order, switch)

    assert on_b.manager.account_id == "C"
    assert on_b.broker.sessions[on_b.client.session_tokens.cst] == "C"
    assert {account for *_, account in on_b.broker.done} <= {"B"}


async def test_late_answer_about_the_account_does_not_replace_a_newer_one(on_b):
    # The read-back after a re-login is answered "A", and by then the account is C.
    on_b.broker.sessions.clear()
    reading_back = on_b.broker.hold(("GET", "/session"))
    reading_back.answer.clear()
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await reading_back.arrived.wait()
    await on_b.manager.switch_account("A")
    reading_back.release.set()
    await reading_back.handled.wait()
    await on_b.manager.switch_account("C")
    reading_back.answer.set()
    result = (await _finish(order))[0]

    assert isinstance(result, CapitalCLIError), result
    assert on_b.broker.done == []
    assert on_b.manager.account_id == "C"


async def test_selecting_the_remembered_account_does_not_undo_a_switch(on_b):
    # As after a start with a cached login: B is remembered, another account is active.
    await on_b.manager._switch("A", remember=False)
    switching = on_b.broker.hold(SWITCH)
    switch = asyncio.create_task(on_b.manager.switch_account("C"))
    await switching.arrived.wait()
    read = asyncio.create_task(on_b.trading.list_positions())  # selects B if still remembered
    await _idle()
    switching.release.set()
    await _finish(switch, read)

    assert on_b.manager.account_id == "C"
    assert on_b.broker.sessions[on_b.client.session_tokens.cst] == "C"


async def test_order_made_before_a_logout_is_refused(on_b):
    positions = on_b.broker.hold(POSITIONS)
    order = asyncio.create_task(on_b.execute(on_b.preview()))
    await positions.arrived.wait()
    positions.answer.clear()
    positions.release.set()
    await positions.handled.wait()
    await on_b.manager.logout()
    positions.answer.set()
    result = (await _finish(order))[0]

    assert isinstance(result, CapitalCLIError), result
    assert result.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert "no account is active now" in result.message
    assert ORDER not in on_b.broker.calls


async def test_client_without_a_session_manager_does_not_compare_accounts(on_b, monkeypatch):
    # Nobody told this client which account is active, so there is nothing to compare with.
    monkeypatch.setattr(on_b.client, "_active_account", None)
    await on_b.client.post("/positions", json={"epic": "GOLD"}, account="B")
    assert on_b.broker.done == [(*ORDER, "B")]
