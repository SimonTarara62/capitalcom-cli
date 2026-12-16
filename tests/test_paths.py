"""Identifiers are checked and encoded before they go into a request path."""

import ast
import pathlib

import pytest

from capital_cli.core.errors import CapitalCLIError, ErrorCode
from capital_cli.core.paths import item_path

PACKAGE = pathlib.Path(__file__).parents[1] / "capital_cli"


@pytest.mark.parametrize(
    "value",
    [
        "GOLD",
        "EUR.USD_W-1~",
        "hierarchy_v1.commodities.energy",
        "00601054-0001-54c4-0000-000080c9003a",
        "o_98c0de50-9cd5-4481-8d81-890c525eeb49",
        "12047155",
        "...",
        ".A",
    ],
)
def test_a_plain_identifier_is_not_changed(value):
    assert item_path("/markets", epic=value) == f"/markets/{value}"


def test_several_identifiers_keep_their_order():
    assert item_path("/watchlists", watchlist_id="12", epic="GOLD") == "/watchlists/12/GOLD"


@pytest.mark.parametrize(
    "value, encoded",
    [
        ("A?x=1", "A%3Fx%3D1"),
        ("A#b", "A%23b"),
        ("A%2Fb", "A%252Fb"),
        ("%2e%2e", "%252e%252e"),
        ("A B", "A%20B"),
        ("A&B;C", "A%26B%3BC"),
        ("Ä", "%C3%84"),
    ],
)
def test_other_characters_are_encoded(value, encoded):
    assert item_path("/markets", epic=value) == f"/markets/{encoded}"


@pytest.mark.parametrize(
    "value, reason",
    [
        (None, "text"),
        (12047155, "text"),
        (b"GOLD", "text"),
        (["GOLD"], "text"),
        ("", "empty"),
        ("  ", "empty"),
        (".", "dots"),
        ("..", "dots"),
        ("../A", "slash"),
        ("A/B", "slash"),
        ("/", "slash"),
        ("A\\B", "slash"),
        ("A\nB", "invisible"),
        ("A\x00", "invisible"),
        ("A\x7f", "invisible"),
        ("A​", "invisible"),
        ("A\ud800", "invisible"),
    ],
)
def test_a_value_that_is_no_identifier_is_refused(value, reason):
    with pytest.raises(CapitalCLIError) as exc:
        item_path("/watchlists", watchlist_id="12", epic=value)
    assert exc.value.code == ErrorCode.INVALID_REQUEST
    assert exc.value.message.startswith("epic ")
    assert reason in exc.value.message


def test_the_message_does_not_repeat_the_value():
    with pytest.raises(CapitalCLIError) as exc:
        item_path("/positions", deal_id="secret/" + "x" * 500)
    assert "secret" not in exc.value.message
    assert len(exc.value.message) < 150
    assert "secret" not in str(exc.value.details)


def _starts_a_path(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and str(node.value).startswith("/")


def _builds_a_path(node: ast.AST) -> bool:
    """Whether this expression puts something behind a text that starts with a slash."""
    if isinstance(node, ast.JoinedStr):
        return len(node.values) > 1 and _starts_a_path(node.values[0])
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, ast.Add | ast.Mod) and _starts_a_path(node.left)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("format", "join")
        and _starts_a_path(node.func.value)
    )


@pytest.mark.parametrize(
    "code", ['f"/a/{x}"', '"/a/" + x', '"/a/%s" % x', '"/a/{}".format(x)', '"/".join(x)']
)
def test_the_search_below_finds_every_way_to_build_a_path(code):
    assert any(_builds_a_path(node) for node in ast.walk(ast.parse(code)))


def test_only_item_path_builds_request_paths():
    found = [
        f"{file.relative_to(PACKAGE)}:{node.lineno}"
        for file in sorted(PACKAGE.rglob("*.py"))
        if file != PACKAGE / "core" / "paths.py"
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if _builds_a_path(node)
    ]
    assert found == [], "use capital_cli.core.paths.item_path for a path with an identifier"
