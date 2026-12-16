"""Request paths with identifiers in them."""

from typing import Any
from urllib.parse import quote

from .errors import CapitalCLIError, ErrorCode


def item_path(collection: str, **identifiers: str) -> str:
    """The path of an item: ``item_path("/positions", deal_id="D1")`` is ``/positions/D1``.

    Every path with an identifier is built here, before anything is sent. Each identifier
    stays one segment of the path and its special characters are encoded, so a request
    reaches the item it names or is refused (``INVALID_REQUEST``, naming the argument).
    """
    return "/".join([collection, *(_segment(*item) for item in identifiers.items())])


def check_identifier(name: str, value: Any) -> None:
    """Refuse a value that cannot be one segment of a path.

    This is no list of allowed characters, because the broker does not document the form
    of its identifiers. A slash is refused and not encoded, because servers do not agree on
    what an encoded one means. The message leaves the value out: it can be long or unreadable.
    """
    if not isinstance(value, str):
        reason = f"must be text, not {type(value).__name__}"
    elif not value.strip():
        reason = "must not be empty"
    elif value in (".", ".."):
        reason = "must not consist of dots"
    elif "/" in value or "\\" in value:
        reason = "must not contain a slash or backslash"
    elif not value.isprintable():
        reason = "must not contain line breaks or other invisible characters"
    else:
        return
    raise CapitalCLIError(ErrorCode.INVALID_REQUEST, f"{name} {reason}.")


def _segment(name: str, value: str) -> str:
    check_identifier(name, value)
    return quote(value, safe="")
