"""P2: the one place that stores the request id (a ContextVar)."""

from __future__ import annotations

import re
import uuid
from contextvars import ContextVar, Token

_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")


def valid_request_id(value: object) -> str | None:
    return value if isinstance(value, str) and _REQUEST_ID_PATTERN.fullmatch(value) else None


def new_request_id(candidate: str | None = None, fallback: str | None = None) -> str:
    """Keep a valid X-Request-ID; use the X-Correlation-ID alias only when it is absent.

    A present but invalid X-Request-ID is replaced, never swapped for the alias (P1, D8).
    """
    chosen = candidate if candidate is not None else fallback
    return valid_request_id((chosen or "").strip()) or str(uuid.uuid4())


def bind_request_id(request_id: str | None) -> Token[str | None]:
    return _request_id.set(valid_request_id(request_id))


def reset_request_id(token: Token[str | None]) -> None:
    try:
        _request_id.reset(token)
    except ValueError:
        # Reset from another context (child task): that context dies with the request.
        return


def get_request_id() -> str | None:
    return _request_id.get()
