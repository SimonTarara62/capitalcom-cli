"""Output rendering: Rich tables for humans, raw JSON for scripts."""

from __future__ import annotations

import codecs
import contextlib
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text


def resolve_no_color(flag: bool = False) -> bool:
    """Decide whether to disable ANSI color (clig.dev / NO_COLOR conventions)."""
    if flag:
        return True
    if os.environ.get("NO_COLOR") is not None:  # presence alone disables color (no-color.org)
        return True
    if os.environ.get("CAPCTL_NO_COLOR"):
        return True
    if os.environ.get("TERM") == "dumb":
        return True
    return False


def _json_escape(error: UnicodeError) -> tuple[str, int]:
    """Codec error handler: each character that cannot be encoded, as JSON escapes it."""
    if not isinstance(error, UnicodeEncodeError):
        raise error
    units = error.object[error.start : error.end].encode("utf-16-be", "surrogatepass")
    escapes = (f"\\u{units[i]:02x}{units[i + 1]:02x}" for i in range(0, len(units), 2))
    return "".join(escapes), error.end


_ESCAPE = "capctl-json-escape"
codecs.register_error(_ESCAPE, _json_escape)


def _escape_what_cannot_be_written() -> None:
    """Make stdout and stderr write a character they cannot encode as its escape.

    The broker's answers are JSON, and JSON can hold half of a surrogate pair, which no
    encoding can write. By default stdout raises on it in the middle of the output,
    possibly after an order was sent. In UTF-8 nothing else is affected. The escape
    (``\\ud800``) is the one JSON itself uses, so JSON output stays valid and loses
    nothing, also where the encoding lacks more characters than that.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            # A stream that cannot be changed keeps its own behaviour.
            with contextlib.suppress(Exception):
                reconfigure(errors=_ESCAPE)


def _fmt(value: Any) -> str:
    """Format a scalar for table display."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "✓" if value else "✗"
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


class Output:
    """Renders command results either as Rich tables or as JSON.

    Values and messages are printed as ``Text``: they can hold text from the broker, and
    Rich would take ``[...]`` in it for markup (and fail on ``[/...]``). For the same
    reason no character may end the output (``_escape_what_cannot_be_written``).
    """

    def __init__(
        self,
        json_mode: bool = False,
        *,
        no_color: bool | None = None,
        plain: bool = False,
    ) -> None:
        self.json_mode = json_mode
        self.plain = plain
        self.no_color = resolve_no_color() if no_color is None else no_color
        _escape_what_cannot_be_written()
        self.console = Console(no_color=self.no_color)
        self.err = Console(stderr=True, no_color=self.no_color)

    def _print_json(self, payload: Any) -> None:
        self.console.print_json(json.dumps(payload, default=str))

    def record(self, payload: dict[str, Any], *, title: str | None = None) -> None:
        """Render a single object as a two-column key/value table."""
        if self.json_mode:
            self._print_json(payload)
            return
        if self.plain:
            for key, value in payload.items():
                print(f"{key}\t{_fmt(value)}")
            return
        table = Table(show_header=False, title=title, title_justify="left", expand=False)
        table.add_column("Field", style="bold cyan", no_wrap=True)
        table.add_column("Value")
        for key, value in payload.items():
            table.add_row(Text(str(key)), Text(_fmt(value)))
        self.console.print(table)

    def rows(
        self,
        items: Sequence[dict[str, Any]],
        columns: Sequence[str],
        *,
        title: str | None = None,
    ) -> None:
        """Render a list of objects as a multi-column table."""
        if self.json_mode:
            self._print_json(list(items))
            return
        if self.plain:
            for item in items:
                print("\t".join(_fmt(item.get(col)) for col in columns))
            return
        if not items:
            self.console.print("[dim]No results.[/]")
            return
        table = Table(title=title, title_justify="left", header_style="bold cyan")
        for col in columns:
            table.add_column(col)
        for item in items:
            table.add_row(*[Text(_fmt(item.get(col))) for col in columns])
        self.console.print(table)

    def json_line(self, payload: Any) -> None:
        """Print ONE compact JSON object to stdout and flush.

        Used for NDJSON streaming so an agent watch-loop can consume each
        tick/bar/snapshot as it arrives (one ``json.loads``-able line each),
        rather than a single accumulated blob at the end.
        """
        print(json.dumps(payload, default=str), flush=True)

    def raw(self, payload: Any) -> None:
        """Print a payload as-is (JSON in json mode, pretty otherwise)."""
        if self.json_mode:
            self._print_json(payload)
        else:
            self.console.print(payload)

    def error(self, code: str, message: str) -> None:
        if self.json_mode:
            # Compact, single-line JSON so an agent can `json.loads` the last
            # stderr line regardless of any preceding log output.
            print(
                json.dumps({"ok": False, "error": {"code": code, "message": message}}),
                file=sys.stderr,
                flush=True,
            )
        else:
            self.err.print(f"[bold red]Error[/] [dim]({code})[/]:", Text(message))

    def note(self, message: str) -> None:
        if not self.json_mode:
            self.err.print(Text(message, style="dim"))

    def success(self, message: str) -> None:
        if not self.json_mode:
            self.err.print("[green]✓[/]", Text(message))

    def banner_live(self) -> None:
        """Loud stderr banner before a live (real-money) action."""
        # Intentionally not gated on json_mode: stdout stays pure (stderr only),
        # and this real-money safety signal must always surface.
        self.err.print("[bold white on red] ⚠  LIVE ACCOUNT — real money  [/]")
