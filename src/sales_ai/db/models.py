"""SQLite operational state. Close CRM stays the source of truth for lead data."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid.uuid4())


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC in and out. SQLite drops tzinfo, so normalise at the boundary."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


class Base(DeclarativeBase):
    pass


def _id() -> Mapped[str]:
    return mapped_column(String(36), primary_key=True, default=new_id)


def _created() -> Mapped[datetime]:
    return mapped_column(UTCDateTime(), nullable=False, default=utcnow)


class CallCard(Base):
    __tablename__ = "call_cards"
    id: Mapped[str] = _id()
    lead_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    meeting_id: Mapped[str | None] = mapped_column(String(64), index=True)
    fathom_recording_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    rep_slug: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    call_type: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    fathom_url: Mapped[str] = mapped_column(String(512), nullable=False)
    card_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = _created()


class ApprovalItem(Base):
    __tablename__ = "approval_items"
    id: Mapped[str] = _id()
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    approver_role: Mapped[str] = mapped_column(String(16), nullable=False)
    rep_slug: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    lead_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True, nullable=False, default="pending")
    summary: Mapped[str] = mapped_column(String(256), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    original_text: Mapped[str | None] = mapped_column(Text)
    slack_channel: Mapped[str | None] = mapped_column(String(64))
    slack_ts: Mapped[str | None] = mapped_column(String(64))
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    execution_result_json: Mapped[dict | None] = mapped_column(JSON)
    error_message: Mapped[str | None] = mapped_column(Text)
    snooze_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = _created()


class ScheduledJob(Base):
    __tablename__ = "scheduled_jobs"
    id: Mapped[str] = _id()
    dedupe_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    job_type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    run_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), index=True, nullable=False, default="pending")
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class CommissionPayout(Base):
    __tablename__ = "commission_payouts"
    id: Mapped[str] = _id()
    approval_item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("approval_items.id"), unique=True
    )
    parent_payout_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("commission_payouts.id")
    )
    lead_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    opportunity_id: Mapped[str | None] = mapped_column(String(64), index=True)
    rep_slug: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    deal_amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    rate_percent: Mapped[float] = mapped_column(Float, nullable=False)
    payout_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    setter_slug: Mapped[str | None] = mapped_column(String(64))
    setter_payout_cents: Mapped[int] = mapped_column(Integer, default=0)
    payout_status: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_snapshot_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = _created()


class SentResource(Base):
    __tablename__ = "sent_resources"
    __table_args__ = (UniqueConstraint("lead_id", "resource_id"),)
    id: Mapped[str] = _id()
    lead_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    resource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class DraftDiff(Base):
    __tablename__ = "draft_diffs"
    id: Mapped[str] = _id()
    rep_slug: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    approval_item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    original_text: Mapped[str | None] = mapped_column(Text)
    approved_text: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    created_at: Mapped[datetime] = _created()


class FeedbackEvent(Base):
    __tablename__ = "feedback_events"
    id: Mapped[str] = _id()
    rep_slug: Mapped[str] = mapped_column(String(64), index=True)
    approval_item_id: Mapped[str | None] = mapped_column(String(36))
    rating: Mapped[str] = mapped_column(String(8))
    reason_tag: Mapped[str] = mapped_column(String(32))
    comment: Mapped[str | None] = mapped_column(Text)
    scope_suggestion: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = _created()


class EodReport(Base):
    __tablename__ = "eod_reports"
    __table_args__ = (UniqueConstraint("report_date", "rep_slug", "report_type"),)
    id: Mapped[str] = _id()
    report_date: Mapped[str] = mapped_column(String(10), index=True)
    rep_slug: Mapped[str | None] = mapped_column(String(64))
    report_type: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="generated")
    metrics_json: Mapped[dict] = mapped_column(JSON, default=dict)
    notes_text: Mapped[str | None] = mapped_column(Text)
    slack_ts: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
