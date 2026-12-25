"""Accounting records as imported.

Each one points at the source record (the CSV row) that it came from. Operational data, such
as tasks and exceptions, lives in other tables and refers to these.

A record keeps its id for life and holds its current version. Only an accepted correction
changes it, and stores the replaced values in a `RecordCorrection` in the same transaction.
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, CheckConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, BigId, OrgScoped, UtcDateTime, org_fk, utc_now

# What an accepted correction may change in every kind of record.
_VERSION_FIELDS = frozenset({"version", "reversed_on", "source_record_id"})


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
    # Neither the customer nor the currency: that is another invoice.
    __correctable__ = _VERSION_FIELDS | {
        "number", "issued_on", "due_on", "amount_minor", "memo", "fingerprint", "occurrence",
    }  # fmt: skip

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
    # Counts up with each accepted correction. See RecordCorrection.
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    # The day from which it no longer counts, for a void or a reversal. A void that never
    # counted has the record's own date here.
    reversed_on: Mapped[date | None]
    source_record_id: Mapped[int] = mapped_column(BigId)  # The row behind the current version.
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
    __correctable__ = _VERSION_FIELDS | {
        "customer_id", "received_on", "amount_minor", "method", "reference",
    }  # fmt: skip

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    external_id: Mapped[str] = mapped_column(String(100))  # payment_id in the source system
    received_on: Mapped[date]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    method: Mapped[str | None] = mapped_column(String(60))
    reference: Mapped[str | None] = mapped_column(String(120))  # check number, trace number
    # Counts up with each accepted correction. See RecordCorrection.
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    # The day from which it no longer counts, for a void or a reversal. A void that never
    # counted has the record's own date here.
    reversed_on: Mapped[date | None]
    source_record_id: Mapped[int] = mapped_column(BigId)  # The row behind the current version.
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
    __correctable__ = _VERSION_FIELDS | {"customer_id", "issued_on", "amount_minor", "reason"}

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    customer_id: Mapped[int] = mapped_column(BigId)
    external_id: Mapped[str] = mapped_column(String(100))  # credit_id in the source system
    issued_on: Mapped[date]
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str | None] = mapped_column(String(255))
    # Counts up with each accepted correction. See RecordCorrection.
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    # The day from which it no longer counts, for a void or a reversal. A void that never
    # counted has the record's own date here.
    reversed_on: Mapped[date | None]
    source_record_id: Mapped[int] = mapped_column(BigId)  # The row behind the current version.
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
        org_fk("retired_by_id", "record_corrections"),
        org_fk("source_record_id", "source_records"),
    )
    # invoice_id and unresolved_reason may change when a missing invoice arrives.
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
    __write_once__ = frozenset({"retired_by_id"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    payment_id: Mapped[int | None] = mapped_column(BigId)
    credit_id: Mapped[int | None] = mapped_column(BigId)
    invoice_id: Mapped[int | None] = mapped_column(BigId)
    invoice_reference: Mapped[str] = mapped_column(String(100))
    unresolved_reason: Mapped[str | None] = mapped_column(String(40))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    applied_on: Mapped[date]
    # The correction that replaced or removed this line. A retired line counts nowhere.
    retired_by_id: Mapped[int | None] = mapped_column(BigId)
    source_record_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class RecordCorrection(OrgScoped, Base):
    """One accepted change to one record: what it was, what it became, who decided and why.

    `before` and `after` are complete snapshots, so any version can be read back. They are
    evidence. Balances are calculated from the typed records.
    """

    __tablename__ = "record_corrections"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "entity_type", "entity_id", "to_version"),
        CheckConstraint("to_version = from_version + 1", name="next_version"),
        Index("ix_record_corrections_batch", "org_id", "batch_id"),
        org_fk("source_record_id", "source_records"),
        org_fk("previous_source_record_id", "source_records"),
        org_fk("batch_id", "import_batches"),
        org_fk("accepted_by_id", "memberships", "user_id"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(20))  # invoice, payment or credit
    entity_id: Mapped[int] = mapped_column(BigId)
    from_version: Mapped[int]
    to_version: Mapped[int]
    before: Mapped[dict[str, Any]] = mapped_column(JSON)
    after: Mapped[dict[str, Any]] = mapped_column(JSON)
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSON)  # For people: label and texts.
    reason: Mapped[str] = mapped_column(String(1000))
    previous_source_record_id: Mapped[int] = mapped_column(BigId)
    source_record_id: Mapped[int] = mapped_column(BigId)
    batch_id: Mapped[int] = mapped_column(BigId)
    accepted_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)

    def authorizes(self, record: Base) -> bool:
        return (
            isinstance(record, Invoice | Payment | Credit)
            and self.entity_type == type(record).__name__.lower()
            and self.entity_id == record.id
            and self.to_version == record.version
        )
