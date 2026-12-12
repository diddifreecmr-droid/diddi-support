import logging

from fastapi.testclient import TestClient

from diddi_support.core.config import settings
from diddi_support.core.observability import logging as obs_logging
from diddi_support.main import app


def test_metrics_is_404_without_a_configured_token(monkeypatch):
    monkeypatch.setattr(settings, "metrics_bearer_token", "")
    assert TestClient(app).get("/metrics").status_code == 404


def test_metrics_requires_the_bearer_token(monkeypatch):
    monkeypatch.setattr(settings, "metrics_bearer_token", "s3cret")
    client = TestClient(app)
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Basic s3cret"}).status_code == 401


def test_metrics_exposes_request_counts_by_route_template(monkeypatch):
    monkeypatch.setattr(settings, "metrics_bearer_token", "s3cret")
    client = TestClient(app)
    client.get("/health/live")
    body = client.get("/metrics", headers={"Authorization": "Bearer s3cret"})
    assert body.status_code == 200
    assert (
        'diddisupport_http_requests_total{method="GET",route="/health/live",status_class="2xx"}'
        in body.text
    )
    assert "s3cret" not in body.text


def test_otlp_logs_off_when_endpoint_empty(monkeypatch):
    for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    assert obs_logging.otlp_logs_endpoint() == ""


def test_otlp_logs_endpoint_from_generic_and_specific(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://obs.example/otlp/diddisupport/")
    assert obs_logging.otlp_logs_endpoint() == "https://obs.example/otlp/diddisupport/v1/logs"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "https://obs.example/x/v1/logs")
    assert obs_logging.otlp_logs_endpoint() == "https://obs.example/x/v1/logs"


def test_otlp_logs_endpoint_rejects_credentials(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://user:pw@obs.example")
    try:
        obs_logging.otlp_logs_endpoint()
    except ValueError:
        return
    raise AssertionError("credentials in the endpoint must be rejected")


def test_otlp_handler_exports_redacted_event_with_ids():
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    handler = obs_logging.OtlpJsonLogHandler(provider)
    handler.setFormatter(obs_logging.JsonFormatter())
    log = logging.getLogger("otlp-test")
    log.propagate = False
    log.addHandler(handler)
    from diddi_support.core.observability.context import bind_request_id, reset_request_id

    t = bind_request_id("req-1")
    try:
        log.warning("login token=abc123 failed", extra={"event": "auth.failed"})
    finally:
        reset_request_id(t)
    (record,) = exporter.get_finished_logs()
    attrs = record.log_record.attributes
    assert attrs["request_id"] == "req-1"
    assert attrs["diddi.log.event"] == "auth.failed"
    assert "abc123" not in record.log_record.body
