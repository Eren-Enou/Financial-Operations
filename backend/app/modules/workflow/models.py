"""Follow-up work: tasks, notes, correspondence and promises to pay."""

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, BigId, OrgScoped, UtcDateTime, org_fk, utc_now


class Task(OrgScoped, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        Index("ix_tasks_status", "org_id", "status"),
        org_fk("assignee_id", "memberships", "user_id"),
        org_fk("created_by_id", "memberships", "user_id"),
        org_fk("resolved_by_id", "memberships", "user_id"),
        org_fk("customer_id", "customers"),
        org_fk("invoice_id", "invoices"),
        org_fk("exception_id", "financial_exceptions"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")
    priority: Mapped[str] = mapped_column(String(20), default="normal")
    due_on: Mapped[date | None]
    assignee_id: Mapped[int | None] = mapped_column(BigId)
    customer_id: Mapped[int | None] = mapped_column(BigId)
    invoice_id: Mapped[int | None] = mapped_column(BigId)
    exception_id: Mapped[int | None] = mapped_column(BigId)
    created_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
    resolved_by_id: Mapped[int | None] = mapped_column(BigId)
    resolved_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    resolution: Mapped[str | None] = mapped_column(Text)


class TaskNote(OrgScoped, Base):
    __tablename__ = "task_notes"
    __table_args__ = (
        Index("ix_task_notes_task", "org_id", "task_id"),
        org_fk("task_id", "tasks"),
        org_fk("author_id", "memberships", "user_id"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    task_id: Mapped[int] = mapped_column(BigId)
    author_id: Mapped[int] = mapped_column(BigId)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class Correspondence(OrgScoped, Base):
    """A contact with a customer, written up by hand. Nothing is ever sent from here."""

    __tablename__ = "correspondence"
    __table_args__ = (
        Index("ix_correspondence_customer", "org_id", "customer_id"),
        org_fk("customer_id", "customers"),
        org_fk("invoice_id", "invoices"),
        org_fk("task_id", "tasks"),
        org_fk("created_by_id", "memberships", "user_id"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    invoice_id: Mapped[int | None] = mapped_column(BigId)
    task_id: Mapped[int | None] = mapped_column(BigId)
    channel: Mapped[str] = mapped_column(String(20))
    direction: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))  # draft or logged
    contact: Mapped[str | None] = mapped_column(String(200))
    subject: Mapped[str | None] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    occurred_on: Mapped[date | None]  # Null while it is a draft.
    created_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class PromiseToPay(OrgScoped, Base):
    __tablename__ = "promises_to_pay"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        Index("ix_promises_to_pay_customer", "org_id", "customer_id"),
        org_fk("customer_id", "customers"),
        org_fk("invoice_id", "invoices"),
        org_fk("task_id", "tasks"),
        org_fk("created_by_id", "memberships", "user_id"),
    )
    __immutable__ = frozenset(
        {"org_id", "customer_id", "amount_minor", "currency", "promised_on", "expected_on"}
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    invoice_id: Mapped[int | None] = mapped_column(BigId)
    task_id: Mapped[int | None] = mapped_column(BigId)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    promised_on: Mapped[date]
    expected_on: Mapped[date]
    status: Mapped[str] = mapped_column(String(20), default="open")
    note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
