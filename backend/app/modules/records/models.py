"""Accounting records as imported. The application reads them and never edits them.

Each one points at the source record (the CSV row) that it came from. Operational data, such
as tasks and exceptions, lives in other tables and refers to these.
"""

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, BigId, OrgScoped, UtcDateTime, org_fk, utc_now


class Customer(OrgScoped, Base):
    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "code"),
        org_fk("source_record_id", "source_records"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    code: Mapped[str] = mapped_column(String(100))  # customer_id in the source system
    name: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(60))
    payment_terms_days: Mapped[int | None]
    source_record_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class Invoice(OrgScoped, Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        # The same content may appear twice in a source system, which is worth flagging, so the
        # occurrence is part of the identity. Importing that content again adds nothing.
        UniqueConstraint("org_id", "fingerprint", "occurrence"),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        Index("ix_invoices_number_key", "org_id", "number_key"),
        Index("ix_invoices_customer", "org_id", "customer_id"),
        org_fk("customer_id", "customers"),
        org_fk("source_record_id", "source_records"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    number: Mapped[str] = mapped_column(String(100))
    number_key: Mapped[str] = mapped_column(String(100))  # letters and digits only, upper case
    issued_on: Mapped[date]
    due_on: Mapped[date | None]  # Null means unknown. It is never assumed.
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    memo: Mapped[str | None] = mapped_column(String(500))
    fingerprint: Mapped[str] = mapped_column(String(64))
    occurrence: Mapped[int]
    source_record_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class Payment(OrgScoped, Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "external_id"),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        Index("ix_payments_customer", "org_id", "customer_id"),
        org_fk("customer_id", "customers"),
        org_fk("source_record_id", "source_records"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    external_id: Mapped[str] = mapped_column(String(100))  # payment_id in the source system
    received_on: Mapped[date]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    method: Mapped[str | None] = mapped_column(String(60))
    reference: Mapped[str | None] = mapped_column(String(120))  # check number, trace number
    source_record_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class Credit(OrgScoped, Base):
    """A credit memo: it lowers what the customer owes without cash coming in."""

    __tablename__ = "credits"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "external_id"),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        Index("ix_credits_customer", "org_id", "customer_id"),
        org_fk("customer_id", "customers"),
        org_fk("source_record_id", "source_records"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    external_id: Mapped[str] = mapped_column(String(100))  # credit_id in the source system
    issued_on: Mapped[date]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str | None] = mapped_column(String(255))
    source_record_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class Allocation(OrgScoped, Base):
    """Part of one payment or one credit, applied to one invoice.

    The amount is in the currency of its payment or credit. When the source names an invoice
    that can't be matched with certainty, `invoice_id` stays null and `unresolved_reason` says
    why. Such an amount counts as unapplied until the reference is matched.
    """

    __tablename__ = "allocations"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        CheckConstraint("(payment_id IS NULL) <> (credit_id IS NULL)", name="one_origin"),
        CheckConstraint(
            "(invoice_id IS NULL) = (unresolved_reason IS NOT NULL)", name="resolved_or_reason"
        ),
        Index("ix_allocations_invoice", "org_id", "invoice_id"),
        Index("ix_allocations_payment", "org_id", "payment_id"),
        Index("ix_allocations_credit", "org_id", "credit_id"),
        org_fk("payment_id", "payments"),
        org_fk("credit_id", "credits"),
        org_fk("invoice_id", "invoices"),
        org_fk("source_record_id", "source_records"),
    )
    # invoice_id and unresolved_reason may change once, when a missing invoice arrives.
    __immutable__ = frozenset(
        {
            "org_id",
            "payment_id",
            "credit_id",
            "invoice_reference",
            "amount_minor",
            "applied_on",
            "source_record_id",
        }
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    payment_id: Mapped[int | None] = mapped_column(BigId)
    credit_id: Mapped[int | None] = mapped_column(BigId)
    invoice_id: Mapped[int | None] = mapped_column(BigId)
    invoice_reference: Mapped[str] = mapped_column(String(100))
    unresolved_reason: Mapped[str | None] = mapped_column(String(40))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    applied_on: Mapped[date]
    source_record_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)
