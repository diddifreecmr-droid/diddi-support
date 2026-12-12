"""P4 (outgoing ids on every httpx call) and P6 (OTLP tracing, off when no endpoint)."""

from __future__ import annotations

import os
from urllib.parse import urlparse

import httpx
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from diddi_support.core.observability.context import get_request_id

PROPAGATOR = TraceContextTextMapPropagator()  # W3C only, no baggage.
_ALLOWED_SPAN_ATTRIBUTES = {
    "http.request.method",
    "http.method",
    "http.response.status_code",
    "http.status_code",
    "http.route",
    "messaging.attempt",
}
_provider: TracerProvider | None = None


def service_name() -> str:
    """Telemetry identity: the registry name (DIDDI Observability v1), not the app name."""
    return os.getenv("OTEL_SERVICE_NAME", "").strip() or "diddisupport"


def extract(carrier):
    """Extract a W3C traceparent; malformed values are ignored, ids are never invented."""
    return PROPAGATOR.extract(carrier=carrier, context=Context())


def _propagate_to(url) -> bool:
    """Decision D9: send the correlation ids to every host for now, outside services
    included. A later allow-list of internal DIDDI hosts goes here, in this one place."""
    return True


def add_request_id_header(request: httpx.Request) -> None:
    """P4: put the bound request id on an outgoing call, unless the caller set one."""
    request_id = get_request_id()
    if request_id and "x-request-id" not in request.headers and _propagate_to(request.url):
        request.headers["X-Request-ID"] = request_id


async def _async_add_request_id_header(request: httpx.Request) -> None:
    add_request_id_header(request)


def install_request_id_propagation() -> None:
    """Every httpx client sends X-Request-ID, tracing on or off. Idempotent.

    Adds a request event hook to every Client / AsyncClient when it is created (plain,
    injected and test clients alike). traceparent is added by the httpx instrumentation
    when tracing is on.
    """
    for client_class, hook in (
        (httpx.Client, add_request_id_header),
        (httpx.AsyncClient, _async_add_request_id_header),
    ):
        if getattr(client_class, "_diddi_request_id_hook", False):
            continue
        original_init = client_class.__init__

        def __init__(self, *args, _original=original_init, _hook=hook, **kwargs):
            _original(self, *args, **kwargs)
            hooks = self.event_hooks
            if _hook not in hooks["request"]:
                hooks["request"] = [_hook, *hooks["request"]]
                self.event_hooks = hooks

        client_class.__init__ = __init__
        client_class._diddi_request_id_hook = True


def otlp_endpoint() -> str:
    """Standard OTEL_* names. Empty = tracing off. No credentials or query in the URL."""
    specific = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    generic = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not specific and not generic:
        return ""
    endpoint = specific or generic.rstrip("/") + "/v1/traces"
    parsed = urlparse(endpoint)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("OTLP endpoint must have a host and no credentials or query")
    return endpoint


def sampling_ratio() -> float:
    """ParentBased 10 % in production, 100 % elsewhere; OTEL_TRACES_SAMPLER_ARG overrides."""
    raw = os.getenv("OTEL_TRACES_SAMPLER_ARG", "").strip()
    if raw:
        try:
            return min(max(float(raw), 0.0), 1.0)
        except ValueError:
            pass
    environment = os.getenv("ENVIRONMENT", os.getenv("OTEL_DEPLOYMENT_ENVIRONMENT", ""))
    return 0.1 if environment.lower() in {"production", "prod"} else 1.0


class SafeBatchProcessor(BatchSpanProcessor):
    """Keep only a short list of attributes: no URL, header, query, statement or exception text."""

    def on_end(self, span: ReadableSpan) -> None:
        if not span.context.trace_flags.sampled:
            return
        attributes = {
            key: value
            for key, value in (span.attributes or {}).items()
            if key in _ALLOWED_SPAN_ATTRIBUTES
        }
        safe = ReadableSpan(
            name=span.name[:160],
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=attributes,
            events=(),
            links=span.links,
            kind=span.kind,
            status=trace.Status(span.status.status_code),
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )
        super().on_end(safe)


def configure_tracing(*, exporter: SpanExporter | None = None) -> TracerProvider | None:
    """P4 always; P6 only when an endpoint (or a test exporter) is given."""
    global _provider
    install_request_id_propagation()
    if _provider is not None:
        return _provider
    endpoint = "" if exporter is not None else otlp_endpoint()
    if exporter is None and not endpoint:
        return None
    provider = TracerProvider(
        shutdown_on_exit=False,
        resource=Resource.create({"service.name": service_name()}),
        span_limits=SpanLimits(max_attributes=32, max_events=0, max_links=8),
        sampler=ParentBased(TraceIdRatioBased(sampling_ratio())),
    )
    provider.add_span_processor(
        SafeBatchProcessor(
            exporter or OTLPSpanExporter(endpoint=endpoint, timeout=5),
            max_queue_size=2048,
            max_export_batch_size=256,
            schedule_delay_millis=5000,
            export_timeout_millis=5000,
        )
    )
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)
    _provider = provider
    return provider


def shutdown_tracing() -> None:
    if _provider is not None:
        _provider.force_flush(timeout_millis=4500)
        _provider.shutdown()


def current_trace_fields() -> dict[str, str]:
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {
        "trace_id": format(context.trace_id, "032x"),
        "span_id": format(context.span_id, "016x"),
    }
