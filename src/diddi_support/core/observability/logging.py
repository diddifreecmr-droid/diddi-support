"""P3: one JSON formatter on the root logger (DIDDI Observability v1, section 4.1)."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import UTC, datetime
from time import time_ns
from typing import Any
from urllib.parse import urlparse

from opentelemetry import context as otel_context
from opentelemetry._logs import SeverityNumber
from opentelemetry._logs import get_logger as get_otel_logger
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource

from diddi_support.core.config import settings
from diddi_support.core.observability.context import get_request_id
from diddi_support.core.observability.tracing import current_trace_fields, service_name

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
            "resource": {"service.name": service_name()},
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
                    "resource": {"service.name": service_name()},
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
    _configure_otlp_logs(root)


_OTLP_MARKER = "_diddi_otlp_log_handler"
_log_provider: LoggerProvider | None = None
_SEVERITY = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}


def otlp_logs_endpoint() -> str:
    """Standard OTEL_* names. Empty = log export off. No credentials or query in the URL."""
    specific = os.getenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "").strip()
    generic = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not specific and not generic:
        return ""
    endpoint = specific or generic.rstrip("/") + "/v1/logs"
    parsed = urlparse(endpoint)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("OTLP endpoint must have a host and no credentials or query")
    return endpoint


class OtlpJsonLogHandler(logging.Handler):
    """Export the already-redacted JSON event, never the raw LogRecord extras."""

    def __init__(self, provider: LoggerProvider) -> None:
        super().__init__()
        self._provider = provider

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = json.loads(self.format(record))
            attributes: dict[str, Any] = {
                "diddi.log.schema_version": payload["schema_version"],
                "diddi.log.event": payload["event"],
                **payload["attributes"],
            }
            for field in ("request_id", "trace_id", "span_id"):
                if value := payload.get(field):
                    attributes[field] = value
            get_otel_logger(record.name, logger_provider=self._provider).emit(
                timestamp=int(record.created * 1_000_000_000),
                observed_timestamp=time_ns(),
                context=otel_context.get_current() or None,
                severity_number=_SEVERITY.get(record.levelno, SeverityNumber.INFO),
                severity_text=record.levelname,
                body=payload["message"],
                attributes=attributes,
                event_name=payload["event"],
            )
        except Exception:  # noqa: BLE001 - never log from here (recursion); export must not break traffic
            return


def _configure_otlp_logs(root: logging.Logger) -> None:
    """OTLP HTTP/protobuf log export, off when the endpoint is empty. Headers come from
    OTEL_EXPORTER_OTLP_HEADERS (read by the exporter itself). Idempotent."""
    global _log_provider
    if any(getattr(h, _OTLP_MARKER, False) for h in root.handlers):
        return
    try:
        endpoint = otlp_logs_endpoint()
        if not endpoint:
            return
        provider = LoggerProvider(resource=Resource.create({"service.name": service_name()}))
        provider.add_log_record_processor(
            BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=endpoint, timeout=5),
                max_queue_size=2048,
                schedule_delay_millis=5000,
                export_timeout_millis=5000,
            )
        )
        handler = OtlpJsonLogHandler(provider)
        setattr(handler, _OTLP_MARKER, True)
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
        _log_provider = provider
    except Exception:  # noqa: BLE001 - a bad telemetry config must not stop the service
        logging.getLogger(__name__).warning("otlp logs export disabled: bad configuration")


def shutdown_logging() -> None:
    global _log_provider
    provider, _log_provider = _log_provider, None
    if provider is not None:
        try:
            provider.force_flush(timeout_millis=4500)
            provider.shutdown()
        except Exception:  # noqa: BLE001
            return
