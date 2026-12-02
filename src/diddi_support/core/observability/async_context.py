"""P5: carry request_id + traceparent from event creation to the consumer / worker."""

from __future__ import annotations

import uuid
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from diddi_support.core.observability.context import (
    bind_request_id,
    get_request_id,
    reset_request_id,
    valid_request_id,
)

_propagator = TraceContextTextMapPropagator()
# Reserved payload key that holds the carrier inside the outbox row (never published as payload).
CONTEXT_KEY = "_ctx"
_CARRIER_KEYS = {"traceparent", "tracestate", "request_id"}


def capture_context() -> dict[str, str]:
    """Call when the event is created (inside the request), never when it is published."""
    carrier: dict[str, str] = {}
    _propagator.inject(carrier)
    request_id = get_request_id()
    if request_id:
        carrier["request_id"] = request_id
    return carrier


@contextmanager
def processing_context(carrier, *, attempt: int = 1):
    """Restore the captured ids around one unit of async work; without ids, use a fresh one."""
    carrier = carrier if isinstance(carrier, dict) else {}
    carrier = {
        key: value
        for key, value in carrier.items()
        if key in _CARRIER_KEYS and isinstance(value, str) and len(value) <= 512
    }
    parent = trace.get_current_span(_propagator.extract(carrier)).get_span_context()
    token = bind_request_id(valid_request_id(carrier.get("request_id")) or str(uuid.uuid4()))
    try:
        with trace.get_tracer("diddi_support.async").start_as_current_span(
            "message.process",
            context=Context(),
            kind=trace.SpanKind.CONSUMER,
            links=[trace.Link(parent)] if parent.is_valid else [],
            attributes={"messaging.attempt": attempt},
            record_exception=False,
        ):
            yield
    finally:
        reset_request_id(token)


@contextmanager
def execution_context():
    """One execution id per worker run / scheduled job."""
    token = bind_request_id(str(uuid.uuid4()))
    try:
        yield get_request_id()
    finally:
        reset_request_id(token)
