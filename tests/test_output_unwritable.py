"""A character that the output cannot encode is written escaped. It never ends the command.

The broker's answers are JSON, and JSON can hold half of a surrogate pair (``"\\ud800"``),
which no encoding can write. A command that fails on it after an order was sent would
hide the order.
"""
# ruff: noqa: F811 - pytest fixtures imported from the module that owns the server

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from capital_cli.cli.output import Output
from tests.services.test_identifiers import server  # noqa: F401

BAD = "\ud800ref"
ESCAPED = "\\ud800ref"
PAYLOAD = {"dealReference": BAD, BAD: [BAD, {"note": BAD}], "size": 1}


def _pipe(
    monkeypatch,
    encoding: str = "utf-8",
    *,
    errors: str = "strict",
    stderr_errors: str = "backslashreplace",
) -> SimpleNamespace:
    """stdout and stderr as a pipe has them.

    stdout raises on what it cannot encode (``strict``), or under Python's UTF-8 mode
    writes some lone surrogates as the byte they stand for (``surrogateescape``). stderr
    never raises: Python always opens it with ``backslashreplace``.

    Called in the test itself: pytest puts its own streams back after the fixtures.
    """
    written = {}
    for name, handler in (("stdout", errors), ("stderr", stderr_errors)):
        written[name] = io.BytesIO()
        # No translation of line ends, so that the bytes are the same on Windows.
        stream = io.TextIOWrapper(written[name], encoding=encoding, errors=handler, newline="\n")
        monkeypatch.setattr(sys, name, stream)

    def raw(name: str) -> bytes:
        getattr(sys, name).flush()
        return written[name].getvalue()

    return SimpleNamespace(
        out=lambda: raw("stdout").decode(encoding),
        err=lambda: raw("stderr").decode(encoding),
        out_bytes=lambda: raw("stdout"),
        err_bytes=lambda: raw("stderr"),
    )


def _output(mode: str) -> Output:
    return Output(json_mode=mode == "json", plain=mode == "plain", no_color=True)


MODES = pytest.mark.parametrize("mode", ["json", "plain", "table"])


@MODES
def test_a_record_is_written(monkeypatch, mode):
    pipe = _pipe(monkeypatch)
    _output(mode).record(PAYLOAD, title="Close position")
    if mode == "json":
        assert json.loads(pipe.out()) == PAYLOAD  # JSON's own escape: nothing is lost
    else:
        assert f"dealReference\t{ESCAPED}" in pipe.out().replace(" │ ", "\t").replace("│ ", "")


@MODES
def test_rows_are_written(monkeypatch, mode):
    pipe = _pipe(monkeypatch)
    rows = [{"epic": BAD, "bid": 1}, {"epic": "GOLD", "bid": 2}]
    _output(mode).rows(rows, ["epic", "bid"], title="Markets")
    if mode == "json":
        assert json.loads(pipe.out()) == rows
    else:
        assert ESCAPED in pipe.out() and "GOLD" in pipe.out()


@pytest.mark.parametrize("mode", ["json", "table"])
def test_a_raw_payload_is_written(monkeypatch, mode):
    pipe = _pipe(monkeypatch)
    _output(mode).raw(PAYLOAD)
    if mode == "json":
        assert json.loads(pipe.out()) == PAYLOAD
    else:
        assert ESCAPED in pipe.out()


def test_a_line_of_a_stream_is_written(monkeypatch):
    pipe = _pipe(monkeypatch)
    _output("json").json_line({"epic": BAD})
    assert json.loads(pipe.out()) == {"epic": BAD}


@pytest.mark.parametrize("stderr_errors", ["backslashreplace", "strict"])
@pytest.mark.parametrize("mode", ["json", "table"])
def test_an_error_is_written(monkeypatch, mode, stderr_errors):
    pipe = _pipe(monkeypatch, stderr_errors=stderr_errors)
    _output(mode).error("UPSTREAM_ERROR", f"HTTP 400: {BAD}")
    assert pipe.out() == ""
    if mode == "json":
        assert json.loads(pipe.err())["error"]["message"] == f"HTTP 400: {BAD}"
    else:
        assert f"HTTP 400: {ESCAPED}" in pipe.err()


@pytest.mark.parametrize("stderr_errors", ["backslashreplace", "strict"])
def test_notes_are_written(monkeypatch, stderr_errors):
    """``strict`` is a stderr that a program put in place itself; Python's own never raises."""
    pipe = _pipe(monkeypatch, stderr_errors=stderr_errors)
    out = _output("table")
    out.note(f"note {BAD}")
    out.success(f"done {BAD}")
    assert f"note {ESCAPED}" in pipe.err() and f"done {ESCAPED}" in pipe.err()


# ----- what could be written before is written the same -----

NEVER_RAISE = ["backslashreplace", "replace", "ignore", "xmlcharrefreplace", "namereplace"]


@pytest.mark.parametrize("errors", NEVER_RAISE)
def test_a_stream_that_never_raises_keeps_its_own_way(monkeypatch, errors):
    text = f"note Ö \U0001f600 {BAD}"
    expected = (text + "\n").encode("ascii", errors)
    pipe = _pipe(monkeypatch, "ascii", errors=errors, stderr_errors=errors)
    out = _output("plain")
    out.record({"k": text})
    out.note(text)
    assert (sys.stdout.errors, sys.stderr.errors) == (errors, errors)
    assert pipe.out_bytes() == b"k\t" + expected
    assert pipe.err_bytes() == expected


def test_a_surrogate_that_stands_for_a_byte_is_still_written_as_that_byte(monkeypatch):
    """Python's UTF-8 mode (a C or POSIX locale) sets stdout up this way."""
    pipe = _pipe(monkeypatch, errors="surrogateescape")
    _output("plain").record({"k": "a\udcffb", "mixed": "\udcff\ud800\udc80"})
    assert pipe.out_bytes() == b"k\ta\xffb\nmixed\t\xff\\ud800\x80\n"


def test_an_escape_is_written_in_the_encoding_of_the_stream(monkeypatch):
    """Next to a surrogate written as its byte, too: the codec encodes the escape itself."""
    pipe = _pipe(monkeypatch, "cp037", errors="surrogateescape")
    _output("plain").record({"k": "\udcff\ud800"})
    assert pipe.out_bytes() == "k\t".encode("cp037") + b"\xff" + "\\ud800\n".encode("cp037")


def test_the_own_handler_of_a_stream_keeps_the_last_word_on_what_it_handles(monkeypatch):
    import codecs

    codecs.register_error("test-two-for-one", lambda error: ("?", error.start + 2))
    pipe = _pipe(monkeypatch, "ascii", errors="test-two-for-one")
    _output("plain").record({"k": "aÖÖb"})
    assert pipe.out() == "k\ta?b\n"


def test_a_long_run_of_such_characters_does_not_take_long(monkeypatch):
    """One character per call of the handler took time with the square of the run."""
    import time

    run = "日" * 60_000 + "\ud800" * 60_000
    pipe = _pipe(monkeypatch, "cp1252")
    started = time.perf_counter()
    _output("plain").record({"k": run})
    taken = time.perf_counter() - started
    assert pipe.out() == "k\t" + "\\u65e5" * 60_000 + "\\ud800" * 60_000 + "\n"
    assert taken < 3, f"{taken:.1f} s"  # well under a second when each character is seen once


def test_setting_the_streams_up_twice_changes_nothing_more(monkeypatch):
    _pipe(monkeypatch)
    _output("json")
    first = (sys.stdout.errors, sys.stderr.errors)
    _output("json")
    assert (sys.stdout.errors, sys.stderr.errors) == first
    assert first[1] == "backslashreplace"  # stderr could always be written


# ----- in a real process, with the streams Python itself sets up -----

_SCRIPT = """
from capital_cli.cli.output import Output
out = Output(plain=True, no_color=True)
out.record({"k": "\\ud800 \\udcff \\xd6"})
out.note("note \\xd6 \\U0001f600")
"""


def _run(**env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    return subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", _SCRIPT], env={**clean, **env}, capture_output=True, check=False
    )


def test_real_pipe_in_utf8_mode():
    done = _run(PYTHONUTF8="1")
    assert done.returncode == 0, done.stderr
    assert done.stdout.replace(b"\r\n", b"\n") == b"k\t\\ud800 \xff \xc3\x96\n"
    assert "note Ö \U0001f600".encode() in done.stderr


def test_real_pipe_in_an_encoding_that_lacks_characters():
    done = _run(PYTHONUTF8="0", PYTHONIOENCODING="cp1252")
    assert done.returncode == 0, done.stderr
    assert done.stdout.replace(b"\r\n", b"\n") == b"k\t\\ud800 \\udcff \xd6\n"
    # stderr is Python's own: what it lacks is written its way, as before.
    assert b"note \xd6 \\U0001f600" in done.stderr


def test_text_that_can_be_encoded_is_written_as_it_is(monkeypatch):
    pipe = _pipe(monkeypatch)
    _output("json").record({"name": "Österreich 40 ✓ 日本"})
    assert "Österreich 40 ✓ 日本" in pipe.out()


OTHER_ENCODINGS = pytest.mark.parametrize("encoding", ["ascii", "cp1252", "cp437"])
# Not in cp1252 at all, a control character, outside the first 65536, and half a pair.
MIXED = {"name": f"Österreich \x81 日本 \U0001f600 {BAD}"}


@OTHER_ENCODINGS
def test_json_stays_valid_in_an_encoding_that_lacks_a_character(monkeypatch, encoding):
    pipe = _pipe(monkeypatch, encoding)
    out = _output("json")
    out.record(MIXED)
    out.rows([MIXED], ["name"])
    out.raw(MIXED)
    decoder, text, found = json.JSONDecoder(), pipe.out(), []
    while text.strip():
        value, end = decoder.raw_decode(text.lstrip())
        found.append(value)
        text = text.lstrip()[end:]
    assert found == [MIXED, [MIXED], MIXED]


@OTHER_ENCODINGS
def test_a_table_keeps_what_the_encoding_has_and_escapes_the_rest(monkeypatch, encoding):
    pipe = _pipe(monkeypatch, encoding)
    _output("plain").record({"name": "Öl 日本"})
    kept = "Ö" if encoding != "ascii" else "\\u00d6"
    assert f"name\t{kept}l \\u65e5\\u672c" in pipe.out()


def test_a_stream_that_cannot_be_set_up_is_left_alone(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", None)
    Output(json_mode=True).json_line({"epic": "GOLD"})
    assert json.loads(sys.stdout.getvalue()) == {"epic": "GOLD"}


# ----- through a command: the request was sent, so its result must come out -----


@pytest.fixture
def trading(server, monkeypatch):
    """The ``server`` of the identifier tests, for commands: they build their own config.

    Trading is on only in the config objects made here, never in the environment.
    """
    from capital_cli.core import config as config_mod

    real = config_mod.Config

    def demo_with_trading(**settings):
        config = real(**settings)
        assert config.cap_env.value == "demo"
        config.cap_allow_trading = True
        config.cap_allowed_epics = "ALL"
        return config

    monkeypatch.setattr(config_mod, "Config", demo_with_trading)
    return server


CHANGES = {
    "trade close D1 --yes": "DELETE /positions/D1",
    "trade close D1 --yes --no-wait": "DELETE /positions/D1",
    "trade cancel D1 --yes": "DELETE /workingorders/D1",
    "trade amend-position D1 --stop-level 1 --yes": "PUT /positions/D1",
    "trade amend-order D1 --level 1 --yes": "PUT /workingorders/D1",
}


@pytest.mark.parametrize("flags", [["--json"], ["--plain"], []], ids=["json", "plain", "table"])
@pytest.mark.parametrize("command", CHANGES)
def test_a_sent_request_is_reported_whatever_its_reference_holds(trading, runner, command, flags):
    from capital_cli.cli.app import app

    trading.reference = BAD
    result = runner.invoke(app, [*flags, *command.split()])

    assert CHANGES[command] in trading.arrived
    assert result.exit_code == 0, result.exception
    if flags == ["--json"]:
        assert json.loads(result.stdout)["dealReference"] == BAD
    else:
        assert ESCAPED in result.stdout


def test_a_read_is_reported_whatever_its_text_holds(trading, runner):
    from capital_cli.cli.app import app

    trading.reference = BAD
    result = runner.invoke(app, ["--json", "trade", "position", "D1"])

    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout)["dealReference"] == BAD
