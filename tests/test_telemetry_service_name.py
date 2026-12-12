import json
import logging

from diddi_support.core.observability.logging import JsonFormatter
from diddi_support.core.observability.tracing import service_name


def test_telemetry_uses_the_registry_name_by_default(monkeypatch):
    monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)
    record = logging.LogRecord("x", logging.INFO, "", 0, "hello", (), None)

    assert service_name() == "diddisupport"
    assert json.loads(JsonFormatter().format(record))["resource"]["service.name"] == "diddisupport"


def test_otel_service_name_overrides_it(monkeypatch):
    monkeypatch.setenv("OTEL_SERVICE_NAME", "custom")

    assert service_name() == "custom"
