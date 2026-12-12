"""API metrics (request counter, latency histogram), served at GET /metrics with a bearer."""

from __future__ import annotations

import hmac

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

from diddi_support.core.config import settings

REGISTRY = CollectorRegistry()
REQUESTS = Counter(
    "diddisupport_http_requests_total",
    "HTTP requests by method, route template and status class.",
    ("method", "route", "status_class"),
    registry=REGISTRY,
)
DURATION = Histogram(
    "diddisupport_http_request_duration_seconds",
    "HTTP request duration by method and route template.",
    ("method", "route"),
    registry=REGISTRY,
)


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    """Route is the template (low cardinality), never the raw path."""
    REQUESTS.labels(method, route, f"{status // 100}xx").inc()
    DURATION.labels(method, route).observe(seconds)


def authorized(authorization: str | None) -> bool:
    expected = settings.metrics_bearer_token
    if not expected or not authorization:
        return False
    scheme, _, supplied = authorization.partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(supplied.strip(), expected)


def render() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
