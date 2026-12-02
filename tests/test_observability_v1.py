"""Request correlation (standard section 10, P1-P6) with synthetic data only. No DB, no network."""

import asyncio
import io
import json
import logging
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from diddi_support.core.observability.async_context import (
    CONTEXT_KEY,
    capture_context,
    processing_context,
)
from diddi_support.core.observability.context import (
    bind_request_id,
    get_request_id,
    new_request_id,
    reset_request_id,
)
from diddi_support.core.observability.logging import JsonFormatter
from diddi_support.core.observability.request_logging import RequestLoggingMiddleware
from diddi_support.core.observability.tracing import (
    install_request_id_propagation,
    otlp_endpoint,
    sampling_ratio,
)
from diddi_support.infrastructure.outbox import OutboxRecord, event_envelope
from diddi_support.main import app as support_app

TRACEPARENT = "00-4bf92f3577b68e0e7a8b2f0c00000001-00f067aa0ba902b7-01"
TRACE_ID = "4bf92f3577b68e0e7a8b2f0c00000001"


def _app() -> FastAPI:
    probe = FastAPI()
    seen: dict[str, object] = {}

    @probe.get("/probe")
    async def probe_route() -> dict[str, str | None]:
        await asyncio.sleep(0)
        return {"request_id": get_request_id()}

    @probe.get("/boom")
    async def boom() -> None:
        raise RuntimeError("synthetic crash")

    @probe.get("/slow/{name}")
    async def slow(name: str) -> dict[str, str | None]:
        await asyncio.sleep(0.05 if name == "a" else 0.01)
        return {"request_id": get_request_id()}

    probe.state.seen = seen
    build = probe.build_middleware_stack
    probe.build_middleware_stack = lambda: RequestLoggingMiddleware(build())
    return probe


@pytest.fixture
def client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


@pytest.fixture
def log_lines():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines() if line]
    root.removeHandler(handler)
    root.setLevel(previous)


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    original = trace.get_tracer
    trace.get_tracer = provider.get_tracer
    yield provider, exporter
    trace.get_tracer = original
    provider.shutdown()


def test_valid_id_is_kept_and_returned(client) -> None:
    response = client.get("/probe", headers={"X-Request-ID": "req_abc.123-xyz"})
    assert response.headers["X-Request-ID"] == "req_abc.123-xyz"
    assert response.json() == {"request_id": "req_abc.123-xyz"}


def test_invalid_id_is_replaced_not_swapped_for_alias(client) -> None:
    response = client.get(
        "/probe", headers={"X-Request-ID": "bad id!", "X-Correlation-ID": "alias-1"}
    )
    assert response.headers["X-Request-ID"] not in {"bad id!", "alias-1"}
    assert new_request_id("x" * 129) != "x" * 129


def test_alias_is_used_only_when_request_id_is_absent(client) -> None:
    response = client.get("/probe", headers={"X-Correlation-ID": "alias-1"})
    assert response.headers["X-Request-ID"] == "alias-1"


def test_id_is_generated_when_absent(client) -> None:
    response = client.get("/probe")
    assert response.headers["X-Request-ID"] == response.json()["request_id"]


def test_header_is_present_on_a_crash_500(client) -> None:
    response = client.get("/boom", headers={"X-Request-ID": "req-crash"})
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "req-crash"


def test_real_app_answers_with_header_on_a_crash_500(monkeypatch) -> None:
    def crash() -> None:
        raise RuntimeError("synthetic crash")

    support_app.add_api_route("/__crash_test", crash)
    try:
        response = TestClient(support_app, raise_server_exceptions=False).get(
            "/__crash_test", headers={"X-Request-ID": "req-real-crash"}
        )
    finally:
        support_app.router.routes.pop()
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "req-real-crash"


def test_access_line_carries_ids_and_route_template(client, log_lines, spans) -> None:
    client.get("/slow/a", headers={"X-Request-ID": "req-log", "traceparent": TRACEPARENT})
    lines = [line for line in log_lines() if line["event"] == "http.request.completed"]
    assert len(lines) == 1
    line = lines[0]
    assert line["request_id"] == "req-log"
    assert line["trace_id"] == TRACE_ID
    assert line["attributes"]["http.route"] == "/slow/{name}"
    assert line["attributes"]["http.response.status_code"] == 200
    assert "duration_ms" in line["attributes"]
    assert line["level"] == "info"


def test_failed_request_is_logged_as_failed(client, log_lines) -> None:
    client.get("/boom", headers={"X-Request-ID": "req-failed"})
    failed = [line for line in log_lines() if line["event"] == "http.request.failed"]
    assert failed and failed[0]["level"] == "error"
    assert failed[0]["request_id"] == "req-failed"


def test_absent_ids_are_omitted_from_a_log_line(log_lines) -> None:
    logging.getLogger("diddi_support.test").info("outside any request")
    line = log_lines()[0]
    assert "request_id" not in line and "trace_id" not in line
    assert line["timestamp"].endswith("Z")


def test_no_leak_between_concurrent_requests() -> None:
    probe = _app()

    async def run() -> list[str]:
        transport = httpx.ASGITransport(app=probe.build_middleware_stack())
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            first, second = await asyncio.gather(
                http.get("/slow/a", headers={"X-Request-ID": "req-A"}),
                http.get("/slow/b", headers={"X-Request-ID": "req-B"}),
            )
        return [first.json()["request_id"], second.json()["request_id"]]

    assert asyncio.run(run()) == ["req-A", "req-B"]
    assert get_request_id() is None


@pytest.mark.asyncio
async def test_outgoing_call_carries_the_request_id_even_with_tracing_off() -> None:
    install_request_id_propagation()
    received: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        received.update(request.headers)
        return httpx.Response(200)

    token = bind_request_id("req-out")
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await http.post("https://idp.example.com/token", data={"a": "b"})
    finally:
        reset_request_id(token)
    assert received["x-request-id"] == "req-out"


@pytest.mark.asyncio
async def test_outgoing_call_keeps_an_explicit_header() -> None:
    install_request_id_propagation()
    received: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        received.update(request.headers)
        return httpx.Response(200)

    token = bind_request_id("req-ctx")
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await http.get("https://x.example.com", headers={"X-Request-ID": "explicit"})
    finally:
        reset_request_id(token)
    assert received["x-request-id"] == "explicit"


def test_outgoing_traceparent_follows_the_active_span(spans) -> None:
    # The instrumentation wraps the real transport, so use a loopback server (no network).
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    received: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            received.update({key.lower(): value for key, value in self.headers.items()})
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    provider, _ = spans
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)
    try:
        with trace.get_tracer("t").start_as_current_span("parent") as span:
            with httpx.Client() as http:
                http.get(f"http://127.0.0.1:{server.server_port}/x")
            expected = format(span.get_span_context().trace_id, "032x")
    finally:
        HTTPXClientInstrumentor().uninstrument()
        server.shutdown()
    assert received["traceparent"].split("-")[1] == expected


def _record(carrier: dict | None, correlation_id: str | None = None) -> OutboxRecord:
    return OutboxRecord(
        id=uuid4(),
        event_type="support.case.updated",
        aggregate_id="case-1",
        aggregate_version=2,
        payload={"case_id": "case-1", "status": "open", CONTEXT_KEY: carrier or {}},
        occurred_at=datetime(2026, 12, 2, tzinfo=UTC),
        attempts=1,
        correlation_id=correlation_id,
        carrier=carrier,
    )


def test_async_carry_event_gets_the_ids_captured_at_creation(spans) -> None:
    token = bind_request_id("req-async")
    try:
        with trace.get_tracer("t").start_as_current_span("request") as span:
            carrier = capture_context()
            trace_id = format(span.get_span_context().trace_id, "032x")
    finally:
        reset_request_id(token)

    envelope = event_envelope(_record(carrier, "req-async"))
    assert envelope["request_id"] == "req-async"
    assert envelope["traceparent"].split("-")[1] == trace_id
    assert CONTEXT_KEY not in envelope["payload"]  # never published as payload


def test_envelope_without_ids_stays_unchanged() -> None:
    envelope = event_envelope(_record(None))
    assert "request_id" not in envelope and "traceparent" not in envelope


def test_async_restore_binds_then_resets(spans) -> None:
    carrier = {"request_id": "req-async", "traceparent": TRACEPARENT, "junk": "x"}
    assert get_request_id() is None
    with processing_context(carrier):
        assert get_request_id() == "req-async"
        link = trace.get_current_span()
        assert link.get_span_context().trace_id != int(TRACE_ID, 16)  # new CONSUMER trace
    assert get_request_id() is None


def test_async_restore_replaces_a_bad_id_and_gives_a_fresh_one_without_carrier() -> None:
    with processing_context({"request_id": "bad id!"}):
        assert get_request_id() not in {None, "bad id!"}
    with processing_context(None):
        assert get_request_id() is not None


def test_tracing_is_off_without_endpoint_and_url_is_validated(monkeypatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    assert otlp_endpoint() == ""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector.example.com:4318/")
    assert otlp_endpoint() == "https://collector.example.com:4318/v1/traces"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://user:pw@collector.example.com")
    with pytest.raises(ValueError):
        otlp_endpoint()


def test_sampling_is_ten_percent_in_production(monkeypatch) -> None:
    monkeypatch.delenv("OTEL_TRACES_SAMPLER_ARG", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert sampling_ratio() == 0.1
    monkeypatch.setenv("ENVIRONMENT", "staging")
    assert sampling_ratio() == 1.0
