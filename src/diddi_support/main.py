from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from diddi_support.core.auth import ServiceAuthenticationError
from diddi_support.core.config import settings
from diddi_support.core.manifest import load_manifest
from diddi_support.core.observability import metrics
from diddi_support.core.observability.logging import configure_logging, shutdown_logging
from diddi_support.core.observability.request_logging import RequestLoggingMiddleware
from diddi_support.core.observability.tracing import configure_tracing
from diddi_support.presentation.internal_router import (
    backoffice_router,
)
from diddi_support.presentation.internal_router import (
    router as internal_router,
)

manifest = load_manifest(Path(settings.manifest_path))


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    shutdown_logging()


app = FastAPI(title=settings.app_name, version=manifest.version, lifespan=lifespan)
app.include_router(internal_router)
app.include_router(backoffice_router)


configure_logging()
configure_tracing()

# Outermost layer, so X-Request-ID is also set on the 500 that Starlette builds for a crash.
_build_middleware_stack = app.build_middleware_stack
app.build_middleware_stack = lambda: RequestLoggingMiddleware(_build_middleware_stack())


@app.exception_handler(ServiceAuthenticationError)
def service_authentication_error_handler(_, exc: ServiceAuthenticationError) -> JSONResponse:
    return JSONResponse(status_code=401, content={"detail": {"code": str(exc)}})


@app.get("/metrics", tags=["observability"], include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    """Prometheus scrape, bearer METRICS_BEARER_TOKEN. No token configured = 404."""
    if not settings.metrics_bearer_token:
        return JSONResponse(status_code=404, content={"detail": "not_found"})
    if not metrics.authorized(request.headers.get("authorization")):
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    body, content_type = metrics.render()
    return Response(content=body, media_type=content_type)


@app.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok", "service": settings.app_name}


@app.get("/health/ready", tags=["health"])
def readiness() -> JSONResponse:
    status = "ready"
    code = 200
    if settings.require_dependencies and (not settings.database_url or not settings.redis_url):
        status = "not_ready"
        code = 503
    return JSONResponse(
        status_code=code,
        content={
            "status": status,
            "service": settings.app_name,
            "components": {
                "configuration": "ok",
                "database": "configured" if settings.database_url else "not_configured",
                "redis": "configured" if settings.redis_url else "not_configured",
            },
        },
    )


@app.get("/support/v1/ping", tags=["support"])
def ping() -> dict[str, str]:
    return {"module": manifest.module, "protocol": manifest.protocol, "status": "ok"}
