"""A request that changes something goes out only on the account it was made for.

Real SessionManager, CapitalClient, RiskEngine and TradingService against a scripted
broker that books a request on the account its session is on when it is processed. Events,
not delays, decide what overlaps, so the tests do not depend on timing or the platform.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from capital_cli.core import session as session_mod
from capital_cli.core.errors import CapitalCLIError, ErrorCode, UpstreamError
from capital_cli.core.models import PreviewResult
from tests.test_session_account_reapply import _env
from tests.test_session_relogin import _Http

ORDER = ("POST", "/positions")
POSITIONS = ("GET", "/positions")
ORDERS = ("GET", "/workingorders")
CONFIRM = ("GET", "/confirms/ref")
CLOSE = ("DELETE", "/positions/D1")
POSITION = ("GET", "/positions/D1")
AMEND = ("PUT", "/positions/D1")
AMEND_ORDER = ("PUT", "/workingorders/D1")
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
        self.outcome: Exception | _Http | None = None  # the request is handled, its answer is lost
        self.refusal: _Http | None = None  # the request is not handled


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
        if hold is not None and hold.refusal is not None:
            return hold.refusal
        response = self._handle(call, json, (headers or {}).get("CST") if known else None)
        if hold is not None:
            hold.handled.set()
            await hold.answer.wait()
            if isinstance(hold.outcome, Exception):
                raise hold.outcome
            return hold.outcome or response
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
        if call == ("DELETE", "/session"):
            del self.sessions[cst]
            return _Http(200, {})
        if call == ("GET", "/session"):
            return _Http(200, {"accountId": self.sessions[cst]})
        if call == POSITIONS:
            return _Http(200, {"positions": []})
        if call == POSITION:
            return _Http(200, {"position": {"dealId": "D1", "direction": "BUY", "size": 1}})
        if call == ORDERS:
            return _Http(200, {"workingOrders": [{"workingOrderData": {"dealId": "D1"}}]})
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

    def preview(self, account: str = "B", **order: Any) -> str:
        preview = PreviewResult(
            normalized_request={"epic": "GOLD", "direction": "BUY", "size": 1.0, **order},
            checks=[],
            all_checks_passed=True,
            account_id=account,
        )
        self.risk.state.save_preview(preview)
        return preview.preview_id

    def execute(self, preview_id: str, *, wait: bool = False):
        return self.trading.execute_position(preview_id, confirm=True, wait=wait)

    def new_process(self) -> None:
        """Go on as the next ``capctl`` command would: only the state file is left."""
        session_mod.reset_session_manager()
        self.client.session_tokens = None
        self.manager = session_mod.get_session_manager()

    def broker_account(self) -> str:
        """The account the current session is on at the broker."""
        return self.broker.sessions[self.client.session_tokens.cst]


@pytest.fixture
def setup(monkeypatch, tmp_path):
    """Not logged in; trading is on for this in-memory config only."""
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
    yield _Setup(manager, client, broker, get_risk_engine(), TradingService(), audit_file)
    session_mod.reset_session_manager()
    reset_risk_engine()


@pytest.fixture
async def on_b(setup):
    """Logged in, account B selected."""
    await setup.manager.login()
    await setup.manager.switch_account("B")
    setup.broker.calls.clear()
    return setup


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


@pytest.mark.parametrize(
    "method, read, sent",
    [("amend_position", POSITION, AMEND), ("amend_order", ORDERS, AMEND_ORDER)],
)
async def test_amend_is_refused_when_the_account_changed_after_the_read(on_b, method, read, sent):
    reading = on_b.broker.hold(read)
    amend = asyncio.create_task(
        getattr(on_b.trading, method)("D1", body={"stopLevel": 1.0}, confirm=True, wait=False)
    )
    await reading.arrived.wait()
    await on_b.manager.switch_account("A")
    reading.release.set()

    _assert_refused((await _finish(amend))[0])
    assert sent not in on_b.broker.calls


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
    assert on_b.broker_account() == "A"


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
    assert on_b.broker_account() == "C"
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
    on_b.broker.calls.clear()
    switching = on_b.broker.hold(SWITCH)
    switch = asyncio.create_task(on_b.manager.switch_account("C"))
    await switching.arrived.wait()
    read = asyncio.create_task(on_b.trading.list_positions())  # selects B if still remembered
    await _idle()
    assert on_b.broker.calls == [SWITCH]
    switching.release.set()
    await _finish(switch, read)

    assert on_b.manager.account_id == "C"
    assert on_b.broker_account() == "C"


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


# --- when the account of a session is not certain, the session is not used any more ---


def _assert_next_order_is_on_b(setup, result: dict[str, Any]) -> None:
    assert result["active_account_id"] == "B"
    assert setup.broker.done[-1][-1] == "B"
    assert setup.broker_account() == setup.manager.account_id == "B"


@pytest.mark.parametrize("sent", [True, False], ids=["switch_sent", "switch_waiting"])
async def test_cancelled_login_does_not_leave_a_session_on_the_default_account(on_b, sent):
    if sent:
        selecting = on_b.broker.hold(SWITCH)
        login = asyncio.create_task(on_b.manager.login(force=True))
        await selecting.arrived.wait()
    else:
        sending = on_b.broker.hold(CLOSE)
        close = asyncio.create_task(on_b.client.delete("/positions/D1"))
        await sending.arrived.wait()
        login = asyncio.create_task(on_b.manager.login(force=True))
        await _idle()
        assert SWITCH not in on_b.broker.calls
    login.cancel()
    await _finish(login)
    if not sent:
        sending.release.set()
        await _finish(close)

    _assert_next_order_is_on_b(on_b, await on_b.execute(on_b.preview()))


@pytest.mark.parametrize(
    "outcome, new_process",
    [(o, new) for o in ("timeout", "dropped", "server_error", "cancelled") for new in (False, True)]
    + [("killed", True)],
)
async def test_order_after_a_switch_with_an_unknown_outcome(on_b, outcome, new_process):
    # The broker did switch to A, but this process never learned it.
    switching = on_b.broker.hold(SWITCH)
    switching.answer.clear()
    switching.release.set()
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await switching.handled.wait()
    if outcome == "cancelled":
        switch.cancel()
        await _finish(switch)
    elif outcome != "killed":
        switching.outcome = {
            "timeout": httpx.ReadTimeout("no answer"),
            "dropped": httpx.ReadError("connection reset"),
            "server_error": _Http(500, {"errorCode": "error.internal"}),
        }[outcome]
        switching.answer.set()
        assert isinstance((await _finish(switch))[0], Exception)

    if new_process:
        on_b.new_process()  # for example `capctl session status`, which does not log in
        on_b.new_process()
        assert on_b.manager.selected_account_id == "B"  # the selection is not lost
    _assert_next_order_is_on_b(on_b, await on_b.execute(on_b.preview()))
    switch.cancel()


@pytest.mark.parametrize("new_process", [False, True], ids=["same_process", "new_process"])
async def test_refused_switch_keeps_the_session(on_b, new_process):
    switching = on_b.broker.hold(SWITCH)
    switching.refusal = _Http(400, {"errorCode": "error.invalid.accountId"})
    switching.release.set()
    assert isinstance((await _finish(on_b.manager.switch_account("X")))[0], CapitalCLIError)

    if new_process:
        on_b.new_process()
    _assert_next_order_is_on_b(on_b, await on_b.execute(on_b.preview()))
    assert LOGIN not in on_b.broker.calls


async def test_switch_on_a_session_that_ended_works_the_next_time(on_b):
    # `capctl session switch` twice: the first one finds out that the session has ended.
    on_b.broker.sessions.clear()
    assert isinstance((await _finish(on_b.manager.switch_account("A")))[0], CapitalCLIError)

    on_b.new_process()
    await on_b.manager.ensure_logged_in()
    await on_b.manager.switch_account("A")
    assert on_b.manager.account_id == on_b.broker_account() == "A"


async def test_refused_switch_is_reported_when_the_state_file_fails(on_b, monkeypatch):
    switching = on_b.broker.hold(SWITCH)
    switching.refusal = _Http(400, {"errorCode": "error.invalid.accountId"})
    switch = asyncio.create_task(on_b.manager.switch_account("X"))
    await switching.arrived.wait()

    def locked(**_: Any) -> None:
        raise CapitalCLIError(ErrorCode.INTERNAL_ERROR, "State file is locked")

    monkeypatch.setattr(on_b.manager._state, "save_session", locked)
    switching.release.set()
    result = (await _finish(switch))[0]

    assert "error.invalid.accountId" in str(result)
    assert on_b.manager.account_id == on_b.broker_account() == "B"


async def test_remembered_account_that_the_broker_refuses_is_named(on_b):
    for attempt in range(2):
        selecting = on_b.broker.hold(SWITCH)
        selecting.refusal = _Http(400, {"errorCode": "error.invalid.accountId"})
        selecting.release.set()
        result = (await _finish(on_b.manager.login(force=True)))[0]
        assert isinstance(result, UpstreamError), result
        assert result.details["status_code"] == 400
        assert "account B" in result.message and "error.invalid.accountId" in result.message
        assert "Log in with another account" in result.message, attempt
        on_b.new_process()

    # The way out that the message names:
    await on_b.manager.login(account_id="C")
    assert on_b.manager.selected_account_id == on_b.manager.account_id == "C"
    assert on_b.broker_account() == "C"


@pytest.mark.parametrize("active", ["A", "B", "C"])
async def test_login_with_an_account_on_a_valid_session_selects_it(on_b, active):
    # A pin (`--account`) may have left the session on an account that is not remembered.
    if active != "B":
        await on_b.manager._switch(active, remember=False)
    await on_b.manager.login(account_id="C")

    assert LOGIN not in on_b.broker.calls
    on_b.new_process()
    result = await on_b.trading.close_position("D1", confirm=True, wait=False)
    assert result["active_account_id"] == "C"
    assert on_b.broker.done == [(*CLOSE, "C")]


@pytest.mark.parametrize("status", [400, 403, 429])
@pytest.mark.parametrize("new_process", [False, True], ids=["same_process", "new_process"])
async def test_login_that_is_refused_at_the_account_selection(on_b, status, new_process):
    # The new session exists and stays on A, the broker's default.
    selecting = on_b.broker.hold(SWITCH)
    selecting.refusal = _Http(status, {"errorCode": "error.refused"})
    selecting.release.set()
    assert isinstance((await _finish(on_b.manager.login(force=True)))[0], CapitalCLIError)
    assert not on_b.manager.get_status().logged_in

    if new_process:
        on_b.new_process()
    _assert_next_order_is_on_b(on_b, await on_b.execute(on_b.preview()))


@pytest.mark.parametrize("new_process", [False, True], ids=["same_process", "new_process"])
async def test_session_that_the_broker_reports_on_another_account_is_dropped(on_b, new_process):
    on_b.broker.sessions.clear()
    reading_back = on_b.broker.hold(("GET", "/session"))
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await reading_back.arrived.wait()
    on_b.broker.sessions[on_b.client.session_tokens.cst] = "A"  # the switch did not take
    reading_back.release.set()
    assert isinstance((await _finish(order))[0], CapitalCLIError)
    assert on_b.broker.done == []

    if new_process:
        on_b.new_process()
    _assert_next_order_is_on_b(on_b, await on_b.execute(on_b.preview()))


async def test_account_read_back_late_does_not_mislabel_the_session(on_b):
    # Read back as A during B -> A -> B: the session is on B again when the answer arrives.
    on_b.broker.sessions.clear()
    reading_back = on_b.broker.hold(("GET", "/session"))
    reading_back.answer.clear()
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await reading_back.arrived.wait()
    await on_b.manager.switch_account("A")
    reading_back.release.set()
    await reading_back.handled.wait()
    await on_b.manager.switch_account("B")
    reading_back.answer.set()
    assert isinstance((await _finish(order))[0], CapitalCLIError)
    assert on_b.manager.account_id != "A"

    _assert_next_order_is_on_b(on_b, await on_b.execute(on_b.preview()))


# --- when the active account is not known yet ---


@pytest.mark.parametrize("kind", ["position", "working_order"])
async def test_preview_of_another_account_executed_during_the_first_login(setup, kind):
    selecting = setup.broker.hold(SWITCH)
    login = asyncio.create_task(setup.manager.login(account_id="B"))
    await selecting.arrived.wait()
    if kind == "position":
        execute = setup.execute(setup.preview("A"))
    else:
        preview_id = setup.preview("A", type="LIMIT", level=1.0)
        execute = setup.trading.execute_working_order(preview_id, confirm=True, wait=False)
    order = asyncio.create_task(execute)
    await _idle()
    selecting.release.set()
    result = (await _finish(order, login))[0]

    assert isinstance(result, CapitalCLIError), result
    assert result.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert setup.broker.done == []


async def test_close_during_the_first_login_names_the_account(setup):
    selecting = setup.broker.hold(SWITCH)
    login = asyncio.create_task(setup.manager.login(account_id="B"))
    await selecting.arrived.wait()
    close = asyncio.create_task(setup.trading.close_position("D1", confirm=True, wait=False))
    await _idle()
    selecting.release.set()

    _assert_next_order_is_on_b(setup, (await _finish(close, login))[0])


async def test_logout_before_the_order_keeps_the_previews_account(on_b):
    # Logged out between the check and the order, then logged in on the default account.
    positions = on_b.broker.hold(POSITIONS)
    positions.answer.clear()
    positions.release.set()
    order = asyncio.create_task(on_b.execute(on_b.preview()))
    await positions.handled.wait()
    await on_b.manager.logout()
    await on_b.manager.login()
    positions.answer.set()

    _assert_refused((await _finish(order))[0])
    assert ORDER not in on_b.broker.calls


@pytest.mark.parametrize("kind", ["position", "working_order"])
async def test_logout_before_the_check_keeps_the_previews_account(on_b, kind):
    # A listener logs out while the execute is still selecting B, so no account is active at
    # the check; the next request logs in again, on the default account.
    await on_b.manager._switch("A", remember=False)
    on_b.manager.add_account_switch_listener(on_b.manager.logout)

    if kind == "position":
        execute = on_b.execute(on_b.preview())
    else:
        preview_id = on_b.preview(type="LIMIT", level=1.0)
        execute = on_b.trading.execute_working_order(preview_id, confirm=True, wait=False)
    result = (await _finish(execute))[0]

    assert isinstance(result, CapitalCLIError), result
    assert result.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert on_b.broker.done == []


# --- re-logins, failures and event loops ---


async def test_second_relogin_does_not_undo_a_switch(on_b):
    # Both requests go out without a session, so neither 401 tells which session it was for.
    on_b.manager.tokens = on_b.client.session_tokens = None
    logging_in = on_b.broker.hold(LOGIN)
    closes = [asyncio.create_task(on_b.client.delete(f"/positions/{n}")) for n in "12"]
    await logging_in.arrived.wait()
    switch = asyncio.create_task(on_b.manager.switch_account("C"))
    await _idle()
    logging_in.release.set()
    await _finish(*closes, switch)

    assert on_b.manager.account_id == on_b.broker_account() == "C"


async def test_requests_waiting_for_a_switch_that_fails_share_one_login(on_b):
    switching = on_b.broker.hold(SWITCH)
    switching.outcome = httpx.ReadTimeout("no answer")
    switch = asyncio.create_task(on_b.manager.switch_account("A"))
    await switching.arrived.wait()
    waiting = [asyncio.create_task(on_b.client.get("/positions")) for _ in range(3)]
    waiting.append(asyncio.create_task(on_b.client.delete("/positions/D1")))
    await _idle()
    switching.release.set()
    _, *results = await _finish(switch, *waiting)

    assert not any(isinstance(r, Exception) for r in results), results
    assert on_b.broker.calls.count(LOGIN) == 1
    assert on_b.broker.done == [(*CLOSE, "B")]


async def test_order_rejected_after_a_logout_does_not_log_in_again(on_b):
    on_b.broker.sessions.clear()
    sending = on_b.broker.hold(ORDER)
    order = asyncio.create_task(on_b.client.post("/positions", json={"epic": "GOLD"}))
    await sending.arrived.wait()
    await on_b.manager.logout()
    sending.release.set()
    result = (await _finish(order))[0]

    assert isinstance(result, CapitalCLIError), result
    assert result.code == ErrorCode.PREVIEW_ACCOUNT_MISMATCH
    assert LOGIN not in on_b.broker.calls


async def test_switch_goes_ahead_after_an_order_that_failed(on_b):
    sending = on_b.broker.hold(ORDER)
    sending.outcome = httpx.ReadTimeout("no answer")
    sending.release.set()
    assert isinstance((await _finish(on_b.execute(on_b.preview())))[0], CapitalCLIError)

    await asyncio.wait_for(on_b.manager.switch_account("A"), timeout=5)
    assert on_b.broker_account() == "A"


@pytest.mark.parametrize("how", ["login", "relogin", "reapply"])
async def test_listeners_run_after_every_switch_and_may_need_a_login_themselves(on_b, how):
    runs = 0

    async def listener() -> None:
        nonlocal runs
        runs += 1
        if runs == 1:
            on_b.broker.sessions.clear()  # the listener's own request is answered with 401
        await on_b.client.get("/positions")

    if how == "reapply":
        await on_b.manager._switch("A", remember=False)
    on_b.manager.add_account_switch_listener(listener)
    if how == "login":
        call = on_b.manager.login(force=True)
    elif how == "relogin":
        on_b.broker.sessions.clear()
        call = on_b.client.get("/positions")
    else:
        call = on_b.manager.ensure_logged_in()
    await asyncio.wait_for(call, timeout=5)

    assert runs == 2
    assert on_b.manager.account_id == on_b.broker_account() == "B"


def test_one_event_loop_after_another(setup):
    async def order_during_a_switch(to: str) -> None:
        switching = setup.broker.hold(SWITCH)
        switch = asyncio.create_task(setup.manager.switch_account(to))
        await switching.arrived.wait()
        order = asyncio.create_task(setup.client.post("/positions", json={"epic": "GOLD"}))
        await _idle()
        switching.release.set()
        result, switched = await _finish(order, switch)
        assert isinstance(result, CapitalCLIError), result
        assert switched == {}

        sending = setup.broker.hold(ORDER)
        order = asyncio.create_task(setup.client.post("/positions", json={"epic": "GOLD"}))
        await sending.arrived.wait()
        switch = asyncio.create_task(setup.manager.switch_account("A"))
        await _idle()
        sending.release.set()
        assert not any(isinstance(r, Exception) for r in await _finish(order, switch))

    asyncio.run(setup.manager.login())
    asyncio.run(order_during_a_switch("B"))
    asyncio.run(order_during_a_switch("C"))
    assert [account for *_, account in setup.broker.done] == ["B", "C"]


def test_loop_that_ended_with_an_order_on_its_way_does_not_block_the_next(setup):
    async def log_in_and_send() -> asyncio.Task:
        await setup.manager.login()
        sending = setup.broker.hold(ORDER)
        order = asyncio.create_task(setup.client.post("/positions", json={"epic": "GOLD"}))
        await sending.arrived.wait()
        return order

    first = asyncio.new_event_loop()
    order = first.run_until_complete(log_in_and_send())
    try:
        asyncio.run(asyncio.wait_for(setup.manager.switch_account("B"), timeout=5))
        assert setup.manager.account_id == "B"
    finally:
        order.cancel()
        first.run_until_complete(asyncio.gather(order, return_exceptions=True))
        first.close()


@pytest.mark.parametrize("closed", [False, True], ids=["stopped", "closed"])
@pytest.mark.parametrize("what", ["login", "switch"])
def test_loop_that_ended_in_the_middle_of_a_login_or_switch(setup, what, closed):
    async def stop_halfway() -> asyncio.Task:
        await setup.manager.login()
        await setup.manager.switch_account("B")
        switching = setup.broker.hold(SWITCH)
        if what == "login":
            task = asyncio.create_task(setup.manager.login(force=True))
            await switching.arrived.wait()
        else:
            switching.answer.clear()
            switching.release.set()
            task = asyncio.create_task(setup.manager.switch_account("A"))
            await switching.handled.wait()
        return task

    first = asyncio.new_event_loop()
    task = first.run_until_complete(stop_halfway())
    if closed:  # without cancelling its tasks, unlike asyncio.run()
        first.run_until_complete(first.shutdown_asyncgens())
    try:
        result = asyncio.run(asyncio.wait_for(setup.execute(setup.preview()), timeout=5))
        _assert_next_order_is_on_b(setup, result)
    finally:
        task.cancel()
        first.run_until_complete(asyncio.gather(task, return_exceptions=True))
        first.close()
