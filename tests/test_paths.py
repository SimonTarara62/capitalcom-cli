"""Identifiers are checked and encoded before they go into a request path."""

import ast
import pathlib
from collections.abc import Iterator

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
        (".", '"." or ".."'),
        ("..", '"." or ".."'),
        (" .. ", '"." or ".."'),
        ("../A", "slash"),
        ("A/B", "slash"),
        ("/", "slash"),
        ("A\\B", "backslash"),
        ("A%2FB", "percent sign"),
        ("A%", "percent sign"),
        ("A" * 1001, "longer than 1000"),
        ("A\nB", "invisible"),
        ("A\x00", "invisible"),
        ("A\x7f", "invisible"),
        ("A\u200b", "invisible"),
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


# Where a call has its path: the position among the arguments.
PATH_ARGUMENT = {"get": 0, "post": 0, "put": 0, "delete": 0, "request": 1}
# Passes a path on to the client, so its own calls are checked as well.
PASSES_A_PATH = {"_submit_claimed_order": 2}


def _is_client(node: ast.AST, values: dict[str, list[ast.AST]]) -> bool:
    text = ast.unparse(node)
    if isinstance(node, ast.Name) and any(_is_client(v, {}) for v in values.get(node.id, [])):
        return True
    return text.endswith(("client", "get_client()"))


def _is_checked(node: ast.AST | None, values: dict[str, list[ast.AST]]) -> bool:
    """A fixed text, ``item_path(...)``, or a name or a choice that can only be one of these."""
    if isinstance(node, ast.IfExp):
        return _is_checked(node.body, values) and _is_checked(node.orelse, values)
    if isinstance(node, ast.Name):
        return bool(values.get(node.id)) and all(_is_checked(v, {}) for v in values[node.id])
    return isinstance(node, ast.Constant) or (
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "item_path"
        and all(isinstance(a, ast.Constant) for a in node.args)
    )


def _functions(node: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Outermost functions and methods; the functions inside them belong to them."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            yield child
        else:
            yield from _functions(child)


def _unchecked_paths(code: str) -> list[str]:
    """The path of every client call in ``code`` that may hold an unchecked value."""
    found = []
    for function in _functions(ast.parse(code)):
        values: dict[str, list[ast.AST]] = {}
        for node in ast.walk(function):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    for name in ast.walk(target):
                        if isinstance(name, ast.Name):
                            values.setdefault(name.id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
                values.setdefault(ast.unparse(node.target), []).append(node.value)
            elif isinstance(node, ast.AugAssign):
                values.setdefault(ast.unparse(node.target), []).append(node)
            elif isinstance(node, ast.arg):
                values.setdefault(node.arg, []).append(node)
        if function.name in PASSES_A_PATH:
            values["path"] = [ast.Constant("checked where it is called")]
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute) and node.func.attr in PATH_ARGUMENT:
                if not _is_client(node.func.value, values):
                    continue
                position = PATH_ARGUMENT[node.func.attr]
            elif isinstance(node.func, ast.Name) and node.func.id in PASSES_A_PATH:
                position = PASSES_A_PATH[node.func.id]
            else:
                continue
            named = [k.value for k in node.keywords if k.arg in ("path", "url")]
            path = named[0] if named else next(iter(node.args[position:]), None)
            if not _is_checked(path, values):
                found.append(f"{function.name}: {ast.unparse(node)}")
    return found


@pytest.mark.parametrize(
    "body",
    [
        'client.get(f"/a/{x}")',
        'client.get(f"a/{x}")',
        'client.get(f"{self.BASE}/{x}")',
        'client.get("/a/" + x)',
        'client.get("/a/%s" % x)',
        'client.get("/a/{}".format(x))',
        'client.get("/".join(["/a", x]))',
        "client.get(x)",
        "client.get(path=x)",
        'client.request("DELETE", x)',
        "self.client.put(x, json={})",
        "get_client().delete(x)",
        "c = get_client(); c.post(x)",
        'path = f"/a/{x}"; client.get(path)',
        'path = "/a/"; path += x; client.get(path)',
        'path = item_path("/a", x=x); path = path + x; client.get(path)',
        'client.get("/a" if x else x)',
        'client.get(item_path(f"/a/{x}", y=x))',
        'client.get(item_path("/a/" + x))',
        "client.get(item_path(x))",
        '_submit_claimed_order(risk, "id", x, {}, None)',
    ],
)
def test_the_search_finds_an_unchecked_path(body):
    assert len(_unchecked_paths(f"class A:\n    def f(self, x): {body}")) == 1


def test_the_search_finds_a_parameter_that_is_only_sometimes_checked():
    body = 'if x: path = item_path("/a", x=x)\n    client.get(path)'
    assert len(_unchecked_paths(f"def f(x, path):\n    {body}")) == 1


@pytest.mark.parametrize(
    "body",
    [
        'client.get("/a", params={"x": x})',
        'client.get(item_path("/a", x=x))',
        'path = item_path("/a", x=x) if x else None; client.get(path)',
        '_submit_claimed_order(risk, "id", "/a", {}, None)',
        "cache.get(x)",
    ],
)
def test_the_search_accepts_a_checked_path(body):
    assert _unchecked_paths(f"async def f(x): {body}") == []


def test_every_request_path_is_fixed_or_built_by_item_path():
    found = {
        str(file.relative_to(PACKAGE)): paths
        for file in sorted(PACKAGE.rglob("*.py"))
        if file != PACKAGE / "core" / "http_client.py"  # the client itself passes paths on
        and (paths := _unchecked_paths(file.read_text(encoding="utf-8")))
    }
    assert found == {}, "use capital_cli.core.paths.item_path for a path with an identifier"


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
def test_the_second_search_finds_every_way_to_build_a_path(code):
    assert any(_builds_a_path(node) for node in ast.walk(ast.parse(code)))


def test_no_path_is_built_outside_the_helper():
    """Also finds a path that goes to a client under a name the search above does not know."""
    found = [
        f"{file.relative_to(PACKAGE)}:{node.lineno}"
        for file in sorted(PACKAGE.rglob("*.py"))
        if file != PACKAGE / "core" / "paths.py"
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if _builds_a_path(node)
    ]
    assert found == [], "use capital_cli.core.paths.item_path for a path with an identifier"
