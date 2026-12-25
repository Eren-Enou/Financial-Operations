"""Financial exceptions: what the rules found, and how people dealt with it."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Index, String, Text, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, BigId, OrgScoped, UtcDateTime, org_fk, utc_now


class DetectionRun(OrgScoped, Base):
    """One check of every record against every rule, with what it found.

    A check as of today is live: it brings the exceptions up to date. A check as of another
    date only records what it found, because what was overdue last quarter says nothing about
    what needs attention now. Either can be compared with another.
    """

    __tablename__ = "detection_runs"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        org_fk("created_by_id", "memberships", "user_id"),
        org_fk("batch_id", "import_batches"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    as_of: Mapped[date]
    is_live: Mapped[bool] = mapped_column(default=True, server_default=true())
    new_count: Mapped[int]
    continuing_count: Mapped[int]
    cleared_count: Mapped[int]
    # The import or accepted correction that made it run. Null when a person asked for it. Every
    # change to records comes with a run, so these show what changed between two runs.
    batch_id: Mapped[int | None] = mapped_column(BigId)
    # The newest exception event before this run. Later ones, by people, came after it.
    last_event_id: Mapped[int] = mapped_column(BigId, default=0, server_default="0")
    # How far the records had come, to rebuild them as they were. See receivables/history.py.
    record_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, deferred=True)
    # Null for runs from before snapshots were kept. Those can't be compared.
    findings: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, deferred=True)
    totals: Mapped[dict[str, dict[str, int]] | None] = mapped_column(JSON)
    created_by_id: Mapped[int | None] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class FinancialException(OrgScoped, Base):
    __tablename__ = "financial_exceptions"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "fingerprint"),
        Index("ix_financial_exceptions_status", "org_id", "status"),
        org_fk("customer_id", "customers"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    rule_id: Mapped[str] = mapped_column(String(40))
    # Names the rule and the records, so detecting the same thing again finds this row.
    fingerprint: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(300))
    explanation: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(20))
    classification: Mapped[str] = mapped_column(String(20))  # confirmed or potential
    status: Mapped[str] = mapped_column(String(20), default="open")
    outcome: Mapped[str | None] = mapped_column(String(30))
    customer_id: Mapped[int | None] = mapped_column(BigId)
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    first_detected_on: Mapped[date]
    last_detected_on: Mapped[date]
    is_current: Mapped[bool] = mapped_column(default=True)  # Found by the latest live run?
    # How often it was found again after it had been gone.
    recurrences: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)

    __immutable__ = frozenset({"org_id", "rule_id", "fingerprint", "first_detected_on"})


class ExceptionLink(OrgScoped, Base):
    """A financial record that an exception is about."""

    __tablename__ = "exception_links"
    __table_args__ = (
        UniqueConstraint("exception_id", "entity_type", "entity_id"),
        Index("ix_exception_links_entity", "org_id", "entity_type", "entity_id"),
        org_fk("exception_id", "financial_exceptions"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    exception_id: Mapped[int] = mapped_column(BigId)
    entity_type: Mapped[str] = mapped_column(String(20))
    entity_id: Mapped[int] = mapped_column(BigId)


class ExceptionEvent(OrgScoped, Base):
    """The append-only investigation and resolution history of an exception."""

    __tablename__ = "exception_events"
    __table_args__ = (
        Index("ix_exception_events_exception", "org_id", "exception_id"),
        org_fk("exception_id", "financial_exceptions"),
        org_fk("actor_id", "memberships", "user_id"),
        org_fk("run_id", "detection_runs"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    exception_id: Mapped[int] = mapped_column(BigId)
    run_id: Mapped[int | None] = mapped_column(BigId)  # Set when a check caused it.
    kind: Mapped[str] = mapped_column(String(30))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    outcome: Mapped[str | None] = mapped_column(String(30))
    note: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[int | None] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class ReviewCheckpoint(OrgScoped, Base):
    """The point up to which a person has reviewed the findings. Later changes are news."""

    __tablename__ = "review_checkpoints"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        Index("ix_review_checkpoints_user", "org_id", "user_id"),
        org_fk("run_id", "detection_runs"),
        org_fk("user_id", "memberships", "user_id"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigId)
    user_id: Mapped[int] = mapped_column(BigId)
    last_event_id: Mapped[int] = mapped_column(BigId)  # Decisions up to here were known.
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
