from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from diddi_support.application.context import (
    BusinessContext,
    ContextNotFoundError,
    ContextProviderUnavailableError,
    ContextService,
)
from diddi_support.core.auth import (
    BackofficePrincipal,
    ServiceAuthenticationError,
    ServicePrincipal,
    require_support_agent,
    require_support_service,
    validate_service_claims,
)
from diddi_support.core.config import settings
from diddi_support.infrastructure.context.http import HttpContextProvider, providers_from_settings
from diddi_support.main import app
from diddi_support.presentation import internal_router

RIDE_ID = UUID("11111111-1111-1111-1111-111111111111")


def test_diddishop_connector_is_built_from_service_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "diddisupport_diddishop_base_url", "http://diddishop")
    monkeypatch.setattr(settings, "diddifreeid_service_token_url", "http://identity/token")
    monkeypatch.setattr(settings, "diddisupport_diddishop_service_client_id", "support-shop")
    monkeypatch.setattr(settings, "diddisupport_diddishop_service_client_secret", "secret")

    providers = providers_from_settings()

    assert providers["diddishop"].base_url == "http://diddishop"
    assert providers["diddishop"].scope == "diddishop:support-context:read"
    assert providers["diddishop"].audience == "diddishop"
    assert providers["diddishop"].path_template == "/internal/v1/support/orders/{resource_id}/context"


def test_diddifood_connector_is_built_from_service_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "diddisupport_diddifood_base_url", "http://diddifood")
    monkeypatch.setattr(settings, "diddifreeid_service_token_url", "http://identity/token")
    monkeypatch.setattr(settings, "diddisupport_diddifood_service_client_id", "support-food")
    monkeypatch.setattr(settings, "diddisupport_diddifood_service_client_secret", "secret")

    providers = providers_from_settings()

    assert providers["diddifood"].base_url == "http://diddifood"
    assert providers["diddifood"].scope == "diddifood:support-context:read"
    assert providers["diddifood"].audience == "diddifood"


def test_diddifood_connector_absent_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "diddisupport_diddifood_base_url", "http://diddifood")
    monkeypatch.setattr(settings, "diddisupport_diddifood_service_client_id", "")

    assert "diddifood" not in providers_from_settings()


@pytest.mark.asyncio
async def test_diddifood_context_provider_uses_order_endpoint_and_headers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/internal/v1/support/order/{RIDE_ID}/context"
        assert request.headers["X-Client-ID"] == "support-food"
        assert request.headers["X-Support-Context-Scope"] == "diddifood:support-context:read"
        return httpx.Response(
            200,
            json={
                "protocol": "diddi.context.v1",
                "origin_service": "diddifood",
                "resource_type": "order",
                "resource_id": str(RIDE_ID),
                "data": {"status": "paid"},
                "redacted_fields": [],
                "as_of": "2026-11-28T10:00:00Z",
                "fetched_at": "2026-11-28T10:00:01Z",
            },
        )

    provider = HttpContextProvider(
        base_url="https://diddifood.example",
        scope="diddifood:support-context:read",
        client_id="support-food",
        transport=httpx.MockTransport(handler),
    )

    context = await provider.fetch(resource_type="order", resource_id=RIDE_ID, request_id="req-food")

    assert context.origin_service == "diddifood"


@pytest.mark.asyncio
async def test_diddishop_context_provider_uses_orders_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/internal/v1/support/orders/{RIDE_ID}/context"
        return httpx.Response(
            200,
            json={
                "protocol": "diddi.context.v1",
                "origin_service": "diddishop",
                "resource_type": "order",
                "resource_id": str(RIDE_ID),
                "data": {"status": "paid"},
                "redacted_fields": [],
                "as_of": "2026-11-28T10:00:00Z",
                "fetched_at": "2026-11-28T10:00:01Z",
            },
        )

    provider = HttpContextProvider(
        base_url="https://diddishop-backend.diddifree.com",
        scope="diddishop:support-context:read",
        path_template="/internal/v1/support/orders/{resource_id}/context",
        transport=httpx.MockTransport(handler),
    )

    context = await provider.fetch(resource_type="order", resource_id=RIDE_ID, request_id="req-shop")

    assert context.origin_service == "diddishop"
    assert context.resource_type == "order"


def test_service_identity_claims_require_consistent_service_subject() -> None:
    claims = {
        "token_type": "service",
        "role": "service",
        "status": "active",
        "sub": "service:diddicomms",
        "service": "diddicomms",
    }
    assert validate_service_claims(claims) == "service:diddicomms"


def test_service_identity_claims_reject_subject_service_mismatch() -> None:
    claims = {
        "token_type": "service",
        "role": "service",
        "status": "active",
        "sub": "service:diddicomms",
        "service": "diddigo",
    }
    with pytest.raises(ServiceAuthenticationError, match="SERVICE_IDENTITY_INVALID"):
        validate_service_claims(claims)


def _transport(payload: object, status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/internal/v1/support/ride/{RIDE_ID}/context"
        assert request.headers["X-Support-Context-Scope"] == "diddigo:support-context:read"
        return httpx.Response(status_code, json=payload)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_http_context_provider_reads_standardized_context() -> None:
    provider = HttpContextProvider(
        base_url="http://diddigo",
        scope="diddigo:support-context:read",
        transport=_transport(
            {
                "protocol": "diddi.context.v1",
                "origin_service": "diddigo",
                "resource_type": "ride",
                "resource_id": str(RIDE_ID),
                "data": {"status": "completed", "fare": {"amount": 2500, "currency": "XAF"}},
                "redacted_fields": ["driver.phone"],
                "as_of": "2026-10-20T11:00:00Z",
                "fetched_at": "2026-10-20T11:00:01Z",
            }
        ),
    )

    context = await provider.fetch(resource_type="ride", resource_id=RIDE_ID, request_id="req-1")

    assert context.data["status"] == "completed"
    assert context.redacted_fields == ["driver.phone"]
    assert context.as_of is not None
    assert context.fetched_at is not None


@pytest.mark.asyncio
async def test_http_context_provider_acquires_and_reuses_service_token() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/auth/service/token"):
            assert request.headers["X-Client-ID"] == "diddisupport-staging-diddigo"
            assert request.content == (
                b"grant_type=client_credentials&client_id=diddisupport-staging-diddigo"
                b"&client_secret=secret&audience=diddigo&scope=diddigo%3Asupport-context%3Aread"
            )
            return httpx.Response(200, json={"access_token": "service-token", "expires_in": 600})
        assert request.headers["Authorization"] == "Bearer service-token"
        assert request.headers["X-Client-ID"] == "diddisupport-staging-diddigo"
        return httpx.Response(
            200,
            json={
                "protocol": "diddi.context.v1",
                "origin_service": "diddigo",
                "resource_type": "ride",
                "resource_id": str(RIDE_ID),
                "data": {"status": "completed"},
                "redacted_fields": [],
                "as_of": "2026-10-20T11:00:00Z",
                "fetched_at": "2026-10-20T11:00:01Z",
            },
        )

    provider = HttpContextProvider(
        base_url="https://go-staging.diddifree.com",
        scope="diddigo:support-context:read",
        token_url="https://auth-staging.diddifree.com/identity/v1/auth/service/token",
        client_id="diddisupport-staging-diddigo",
        client_secret="secret",
        audience="diddigo",
        transport=httpx.MockTransport(handler),
    )

    await provider.fetch(resource_type="ride", resource_id=RIDE_ID, request_id="req-1")
    await provider.fetch(resource_type="ride", resource_id=RIDE_ID, request_id="req-2")

    assert calls.count("/identity/v1/auth/service/token") == 1
    assert calls.count(f"/internal/v1/support/ride/{RIDE_ID}/context") == 2


@pytest.mark.asyncio
async def test_context_provider_maps_not_found() -> None:
    provider = HttpContextProvider(
        base_url="http://diddigo",
        scope="diddigo:support-context:read",
        transport=_transport({}, status_code=404),
    )

    with pytest.raises(ContextNotFoundError):
        await provider.fetch(resource_type="ride", resource_id=RIDE_ID, request_id=None)


@pytest.mark.asyncio
async def test_context_service_rejects_mismatched_resource() -> None:
    class FakeProvider:
        async def fetch(self, **_: object) -> BusinessContext:
            return BusinessContext(
                protocol="diddi.context.v1",
                origin_service="diddigo",
                resource_type="order",
                resource_id=RIDE_ID,
                data={},
                redacted_fields=[],
                as_of="2026-10-20T11:00:00Z",
                fetched_at="2026-10-20T11:00:01Z",
            )

    with pytest.raises(ContextProviderUnavailableError, match="CONTEXT_RESOURCE_MISMATCH"):
        await ContextService({"diddigo": FakeProvider()}).get_context(
            origin_service="diddigo",
            resource_type="ride",
            resource_id=RIDE_ID,
            request_id=None,
        )


def test_internal_context_endpoint_returns_owner_context() -> None:
    class FakeProvider:
        async def fetch(self, **_: object) -> BusinessContext:
            return BusinessContext(
                protocol="diddi.context.v1",
                origin_service="diddigo",
                resource_type="ride",
                resource_id=RIDE_ID,
                data={"status": "completed"},
                redacted_fields=[],
                as_of="2026-10-20T11:00:00Z",
                fetched_at="2026-10-20T11:00:01Z",
            )

    original_service = internal_router.context_service
    internal_router.context_service = ContextService({"diddigo": FakeProvider()})
    app.dependency_overrides[require_support_service] = lambda: ServicePrincipal(
        subject="service:diddicomms",
        client_id="diddicomms-support",
        scopes=frozenset({"diddi-support:cases:read"}),
    )
    try:
        response = TestClient(app).get(
            f"/support/v1/internal/context/diddigo/ride/{RIDE_ID}",
            headers={"X-Request-ID": "req-context-1"},
        )
        assert response.status_code == 200
        assert response.json()["data"]["status"] == "completed"
    finally:
        internal_router.context_service = original_service
        app.dependency_overrides.pop(require_support_service, None)


def test_internal_context_endpoint_requires_read_scope() -> None:
    app.dependency_overrides[require_support_service] = lambda: ServicePrincipal(
        subject="service:diddicomms",
        client_id="diddicomms-support",
        scopes=frozenset(),
    )
    try:
        response = TestClient(app).get(
            f"/support/v1/internal/context/diddigo/ride/{RIDE_ID}",
        )
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "SERVICE_SCOPE_FORBIDDEN"
    finally:
        app.dependency_overrides.pop(require_support_service, None)


def test_internal_context_endpoint_rejects_non_diddicomms_caller() -> None:
    app.dependency_overrides[require_support_service] = lambda: ServicePrincipal(
        subject="service:diddigo",
        client_id="diddigo-staging-support",
        scopes=frozenset({"diddi-support:cases:read"}),
    )
    try:
        response = TestClient(app).get(
            f"/support/v1/internal/context/diddigo/ride/{RIDE_ID}",
        )
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "CONTEXT_CALLER_FORBIDDEN"
    finally:
        app.dependency_overrides.pop(require_support_service, None)


def test_case_context_endpoint_resolves_case_reference() -> None:
    case, _ = internal_router.case_service.open_case(
        origin_service="diddigo",
        resource_type="ride",
        resource_id=RIDE_ID,
        reporter_user_id=UUID("22222222-2222-2222-2222-222222222222"),
        category="safety",
        subject="Unsafe ride",
        idempotency_key="context-case-1",
    )

    class FakeProvider:
        async def fetch(self, **_: object) -> BusinessContext:
            return BusinessContext(
                protocol="diddi.context.v1",
                origin_service="diddigo",
                resource_type="ride",
                resource_id=RIDE_ID,
                data={"status": "completed", "driver": {"id": "driver-1"}},
                redacted_fields=[],
                as_of="2026-10-20T11:00:00Z",
                fetched_at="2026-10-20T11:00:01Z",
            )

    original_service = internal_router.context_service
    internal_router.context_service = ContextService({"diddigo": FakeProvider()})
    app.dependency_overrides[require_support_service] = lambda: ServicePrincipal(
        subject="service:diddicomms",
        client_id="diddicomms-support",
        scopes=frozenset({"diddi-support:cases:read"}),
    )
    try:
        response = TestClient(app).get(f"/support/v1/internal/cases/{case.id}/context")
        assert response.status_code == 200
        assert response.json()["case"]["id"] == str(case.id)
        assert response.json()["context"]["data"]["status"] == "completed"
    finally:
        internal_router.context_service = original_service
        app.dependency_overrides.pop(require_support_service, None)


def test_backoffice_context_endpoint_enforces_agent_permission() -> None:
    case, _ = internal_router.case_service.open_case(
        origin_service="diddigo",
        resource_type="ride",
        resource_id=RIDE_ID,
        reporter_user_id=UUID("22222222-2222-2222-2222-222222222222"),
        category="safety",
        subject="Backoffice context",
        idempotency_key="context-case-backoffice-1",
    )

    class FakeProvider:
        async def fetch(self, **_: object) -> BusinessContext:
            return BusinessContext(
                protocol="diddi.context.v1",
                origin_service="diddigo",
                resource_type="ride",
                resource_id=RIDE_ID,
                data={"status": "in_progress"},
                redacted_fields=[],
                as_of="2026-10-20T11:00:00Z",
                fetched_at="2026-10-20T11:00:01Z",
            )

    original_service = internal_router.context_service
    internal_router.context_service = ContextService({"diddigo": FakeProvider()})
    app.dependency_overrides[require_support_agent] = lambda: BackofficePrincipal(
        subject="agent-1",
        permissions=frozenset({"diddi-support:read"}),
    )
    try:
        response = TestClient(app).get(
            f"/support/v1/backoffice/cases/{case.id}/context",
            headers={"X-Request-ID": "req-agent-1"},
        )
        assert response.status_code == 200
        assert response.json()["context"]["data"]["status"] == "in_progress"
    finally:
        internal_router.context_service = original_service
        app.dependency_overrides.pop(require_support_agent, None)


def test_backoffice_context_endpoint_rejects_missing_permission() -> None:
    app.dependency_overrides[require_support_agent] = lambda: BackofficePrincipal(
        subject="agent-2",
        permissions=frozenset(),
    )
    try:
        response = TestClient(app).get(
            "/support/v1/backoffice/cases/11111111-1111-1111-1111-111111111111/context",
        )
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "BACKOFFICE_PERMISSION_FORBIDDEN"
    finally:
        app.dependency_overrides.pop(require_support_agent, None)


def test_business_context_requires_freshness_and_rejects_unknown_envelope_fields() -> None:
    with pytest.raises(ValueError):
        BusinessContext(
            protocol="diddi.context.v1",
            origin_service="diddigo",
            resource_type="ride",
            resource_id=RIDE_ID,
            data={"status": "completed"},
            redacted_fields=[],
        )

    with pytest.raises(ValueError):
        BusinessContext(
            protocol="diddi.context.v1",
            origin_service="diddigo",
            resource_type="ride",
            resource_id=RIDE_ID,
            data={"status": "completed"},
            redacted_fields=[],
            as_of="2026-10-20T11:00:00Z",
            unexpected="must be rejected",
        )
