"""P1: pure ASGI middleware. Reads, validates and answers the request id; one access line."""

from __future__ import annotations

import logging
import time

from opentelemetry import trace
from starlette.datastructures import Headers, MutableHeaders

from diddi_support.core.observability.context import (
    bind_request_id,
    new_request_id,
    reset_request_id,
)
from diddi_support.core.observability.metrics import observe_request
from diddi_support.core.observability.tracing import extract

logger = logging.getLogger("diddi_support.http")
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


class RequestLoggingMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        request_id = new_request_id(headers.get("x-request-id"), headers.get("x-correlation-id"))
        token = bind_request_id(request_id)
        started = time.perf_counter()
        status = 500
        failed = False
        method = scope.get("method", "GET")
        method = method if method in _METHODS else "OTHER"
        try:
            with trace.get_tracer("diddi_support.http").start_as_current_span(
                "HTTP",
                context=extract(dict(headers)),
                kind=trace.SpanKind.SERVER,
                record_exception=False,
                set_status_on_exception=False,
            ) as span:

                async def observed_send(message) -> None:
                    nonlocal status
                    if message["type"] == "http.response.start":
                        status = message["status"]
                        MutableHeaders(scope=message)["X-Request-ID"] = request_id
                    await send(message)

                try:
                    await self.app(scope, receive, observed_send)
                except BaseException:
                    failed = True
                    span.set_status(trace.StatusCode.ERROR)
                    raise
                finally:
                    route = getattr(scope.get("route"), "path", "/_unmatched")
                    duration_ms = round((time.perf_counter() - started) * 1000, 3)
                    observe_request(method, route, status, duration_ms / 1000)
                    span.update_name(f"{method} {route}")
                    span.set_attribute("http.route", route)
                    span.set_attribute("http.request.method", method)
                    span.set_attribute("http.response.status_code", status)
                    if status >= 500:
                        span.set_status(trace.StatusCode.ERROR)
                    bad = failed or status >= 500
                    logger.log(
                        logging.ERROR if bad else logging.INFO,
                        "http.request.failed" if failed else "http.request.completed",
                        extra={
                            "event": "http.request.failed" if failed else "http.request.completed",
                            "method": method,
                            "route": route,
                            "status_code": status,
                            "duration_ms": duration_ms,
                        },
                    )
        finally:
            reset_request_id(token)
