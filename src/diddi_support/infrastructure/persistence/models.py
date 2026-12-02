from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Integer, String, UniqueConstraint, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from diddi_support.core.observability.async_context import CONTEXT_KEY, capture_context
from diddi_support.core.observability.context import get_request_id


class Base(DeclarativeBase):
    pass


class SupportCaseModel(Base):
    __tablename__ = "support_cases"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    origin_service: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    origin_report_id: Mapped[str | None] = mapped_column(String(160))
    reporter_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    category: Mapped[str] = mapped_column(String(80))
    subject: Mapped[str] = mapped_column(String(200))
    priority: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(32))
    assigned_agent_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    resolution_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    aggregate_version: Mapped[int] = mapped_column(Integer, default=1)


class SupportCaseOperationModel(Base):
    __tablename__ = "support_case_operations"
    __table_args__ = (UniqueConstraint("idempotency_key", name="support_case_operations_key_uq"),)

    idempotency_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    case_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SupportMessageOperationModel(Base):
    __tablename__ = "support_message_operations"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="support_message_operations_key_uq"),
    )

    idempotency_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SupportAuditEventModel(Base):
    __tablename__ = "support_audit_events"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    action: Mapped[str] = mapped_column(String(120))
    target_type: Mapped[str] = mapped_column(String(80))
    target_id: Mapped[str] = mapped_column(String(160))
    outcome: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    request_id: Mapped[str | None] = mapped_column(String(160))
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SupportOutboxEventModel(Base):
    __tablename__ = "support_outbox_events"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(160))
    aggregate_type: Mapped[str] = mapped_column(String(80))
    aggregate_id: Mapped[str] = mapped_column(String(160))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    correlation_id: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    aggregate_version: Mapped[int] = mapped_column(Integer, default=1)
    lease_owner: Mapped[str | None] = mapped_column(String(120))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))
    quarantined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupportMessageModel(Base):
    __tablename__ = "support_case_messages"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    case_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    author_type: Mapped[str] = mapped_column(String(20))
    author_id: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(String(10_000))
    visibility: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SupportAttachmentModel(Base):
    __tablename__ = "support_case_attachments"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    case_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    file_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    owner_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    purpose: Mapped[str] = mapped_column(String(80))
    mime_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SosAlertModel(Base):
    __tablename__ = "support_sos_alerts"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    reporter_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    origin_service: Mapped[str] = mapped_column(String(64))
    case_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    source_alert_id: Mapped[str | None] = mapped_column(String(160), unique=True)
    location_latitude: Mapped[float | None]
    location_longitude: Mapped[float | None]
    notification_status: Mapped[str] = mapped_column(String(20))
    handling_status: Mapped[str] = mapped_column(String(20))
    source_notification_sent: Mapped[bool]
    notification_attempts: Mapped[int] = mapped_column(Integer, default=0)
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SupportActionModel(Base):
    __tablename__ = "support_actions"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    case_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True))
    operation_key: Mapped[str] = mapped_column(String(160), unique=True)
    action_type: Mapped[str] = mapped_column(String(80))
    requested_by: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(20))
    provider_reference: Mapped[str | None] = mapped_column(String(160))
    result_code: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


@event.listens_for(SupportOutboxEventModel, "before_insert")
def _capture_correlation(_mapper, _connection, row: SupportOutboxEventModel) -> None:
    """P5: capture request_id + traceparent when the row is created, not when it is published.

    The flush runs inside the request, so the ContextVar and the active span are still bound.
    """
    carrier = capture_context()
    if carrier:
        row.payload = {**row.payload, CONTEXT_KEY: carrier}
    if row.correlation_id is None:
        row.correlation_id = get_request_id()
