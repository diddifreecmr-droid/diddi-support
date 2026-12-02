"""P3: one JSON formatter on the root logger (DIDDI Observability v1, section 4.1)."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from diddi_support.core.config import settings
from diddi_support.core.observability.context import get_request_id
from diddi_support.core.observability.tracing import current_trace_fields

SCHEMA_VERSION = "1.0.0"
_MAX_LINE_BYTES = 64 * 1024
_SENSITIVE = re.compile(
    r"(?i)(authorization|token|secret|password|api[_-]?key|cookie)([\s:=]+)(bearer\s+)?([^\s,;\]}\"']+)"
)
_ATTRIBUTE_FIELDS = {
    "method": "http.request.method",
    "route": "http.route",
    "status_code": "http.response.status_code",
    "duration_ms": "duration_ms",
    "error_code": "error.code",
}
_STANDARD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}
_MAPPED = set(_ATTRIBUTE_FIELDS) | {"event", "request_id"}


def _redact(value: str) -> str:
    return _SENSITIVE.sub(lambda match: f"{match.group(1)}{match.group(2)}***", value)


class JsonFormatter(logging.Formatter):
    def _payload(self, record: logging.LogRecord) -> dict[str, Any]:
        attributes: dict[str, Any] = {}
        for field, target in _ATTRIBUTE_FIELDS.items():
            value = getattr(record, field, None)
            if value is not None:
                attributes[target] = value
        for key, value in record.__dict__.items():
            if key not in _STANDARD and key not in _MAPPED and value is not None:
                attributes[key] = value
        if record.exc_info and record.exc_info[0] is not None:
            attributes["error.type"] = record.exc_info[0].__name__
            attributes["error.message"] = _redact(str(record.exc_info[1]))
        message = _redact(record.getMessage())
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "level": {"WARNING": "warn", "CRITICAL": "fatal"}.get(
                record.levelname, record.levelname.lower()
            ),
            "event": getattr(record, "event", None) or message,
            "message": message,
            "resource": {"service.name": settings.app_name},
            "attributes": attributes,
        }
        request_id = get_request_id()
        if request_id:
            payload["request_id"] = request_id
        payload.update(current_trace_fields())
        return payload

    def format(self, record: logging.LogRecord) -> str:
        try:
            line = json.dumps(
                self._payload(record), ensure_ascii=False, default=str, separators=(",", ":")
            )
            if len(line.encode("utf-8")) <= _MAX_LINE_BYTES:
                return line
            payload = self._payload(record)
            payload["attributes"] = {"truncated": True}
            payload["message"] = payload["message"][:2048]
            return json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
        except Exception:  # noqa: BLE001 - logging never breaks business code
            return json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    "level": "error",
                    "event": "log.serialization_failed",
                    "message": "log event dropped",
                    "resource": {"service.name": settings.app_name},
                    "attributes": {},
                },
                separators=(",", ":"),
            )


def configure_logging(level: str | None = None) -> None:
    """Route application, library and uvicorn logs through the one formatter. Idempotent."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, (level or settings.log_level).upper(), logging.INFO))
    ours = [h for h in root.handlers if getattr(h, "_diddi_json", False)]
    if not ours:
        handler = logging.StreamHandler(sys.stdout)
        handler._diddi_json = True  # type: ignore[attr-defined]
        root.addHandler(handler)
        ours = [handler]
    for handler in ours:
        handler.setFormatter(JsonFormatter())
    # Our access line replaces uvicorn's (which also carries raw client IPs).
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
