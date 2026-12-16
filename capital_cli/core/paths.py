"""Request paths with identifiers in them."""

from typing import Any
from urllib.parse import quote

from .errors import CapitalCLIError, ErrorCode

MAX_LENGTH = 1000  # far above every identifier of the broker, far below httpx's URL limit


def item_path(collection: str, **identifiers: str) -> str:
    """The path of an item: ``item_path("/positions", deal_id="D1")`` is ``/positions/D1``.

    Every path with an identifier is built here, before anything is sent. Special
    characters are encoded. A value that cannot be an identifier is refused
    (``INVALID_REQUEST``, naming the argument).
    """
    return "/".join([collection, *(_segment(*item) for item in identifiers.items())])


def check_identifier(name: str, value: Any) -> None:
    """Refuse a value that cannot be one segment of a path.

    This is no list of allowed characters, because the broker does not document the form
    of its identifiers. A slash and a percent sign are refused and not encoded, because
    servers do not agree on what an encoded one means. The message leaves the value out: it
    can be long or unreadable.
    """
    if not isinstance(value, str):
        reason = f"must be text, not {type(value).__name__}"
    elif not value.strip():
        reason = "must not be empty"
    elif value.strip() in (".", ".."):
        reason = 'must not be "." or ".."'
    elif "/" in value or "\\" in value:
        reason = "must not contain a slash or backslash"
    elif "%" in value:
        reason = "must not contain a percent sign (give it as the broker does, not encoded)"
    elif not value.isprintable():
        reason = "must not contain line breaks or other invisible characters"
    elif len(value) > MAX_LENGTH:
        reason = f"must not be longer than {MAX_LENGTH} characters"
    else:
        return
    raise CapitalCLIError(ErrorCode.INVALID_REQUEST, f"{name} {reason}.")


def _segment(name: str, value: str) -> str:
    check_identifier(name, value)
    return quote(value, safe="")
