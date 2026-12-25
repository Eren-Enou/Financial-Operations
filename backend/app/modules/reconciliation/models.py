"""Balances from another system, and how they compare with the calculated ones.

None of this is an accounting record. Nothing here changes a balance, and no balance is ever
calculated from it. A report and a comparison are stored once and never edited, so an old
result still shows what was compared, even after the records behind it are corrected.
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Index, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, BigId, OrgScoped, UtcDateTime, org_fk, utc_now


class BalanceReport(OrgScoped, Base):
    """A customer aging summary, kept exactly as uploaded, with what the user said it is."""

    __tablename__ = "balance_reports"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        # The same file read in the same way is the same report.
        UniqueConstraint("org_id", "file_sha256", "as_of", "currency", "basis", "aged_by"),
        org_fk("created_by_id", "memberships", "user_id"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_size: Mapped[int]
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    encoding: Mapped[str] = mapped_column(String(20))
    headers: Mapped[list[str]] = mapped_column(JSON)
    mapping: Mapped[dict[str, str | None]] = mapped_column(JSON)
    date_format: Mapped[str] = mapped_column(String(20))
    as_of: Mapped[date]
    currency: Mapped[str] = mapped_column(String(3))
    basis: Mapped[str] = mapped_column(String(30))
    aged_by: Mapped[str] = mapped_column(String(20))
    notices: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    # The report's own total row. Null when it has none.
    stated_total_minor: Mapped[int | None] = mapped_column(BigInteger)
    created_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class BalanceReportRow(OrgScoped, Base):
    """One row of a report. `raw` holds each cell's text, untouched."""

    __tablename__ = "balance_report_rows"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("report_id", "row_number"),
        org_fk("report_id", "balance_reports"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    report_id: Mapped[int] = mapped_column(BigId)
    row_number: Mapped[int]  # As a spreadsheet shows it: the header is row 1.
    raw: Mapped[dict[str, str]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20))
    issues: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    customer_code: Mapped[str | None] = mapped_column(String(100))
    customer_name: Mapped[str | None] = mapped_column(String(255))
    balance_minor: Mapped[int | None] = mapped_column(BigInteger)  # Null means unknown.
    buckets: Mapped[dict[str, int | None] | None] = mapped_column(JSON)


class Reconciliation(OrgScoped, Base):
    """One comparison of a report with the balances as they were calculated at that moment."""

    __tablename__ = "reconciliations"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        Index("ix_reconciliations_report", "org_id", "report_id"),
        org_fk("report_id", "balance_reports"),
        org_fk("created_by_id", "memberships", "user_id"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    report_id: Mapped[int] = mapped_column(BigId)
    report_total_minor: Mapped[int] = mapped_column(BigInteger)
    calculated_total_minor: Mapped[int] = mapped_column(BigInteger)
    # Per status: how many customers, and both sums.
    groups: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    zero_not_listed: Mapped[int]  # Customers with a zero balance that the report leaves out.
    records_version: Mapped[int] = mapped_column(BigId)  # See changes.records_version.
    created_by_id: Mapped[int] = mapped_column(BigId)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utc_now)


class ReconciliationLine(OrgScoped, Base):
    """One customer's two balances. `evidence` holds what the calculated one was made of."""

    __tablename__ = "reconciliation_lines"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        Index("ix_reconciliation_lines_reconciliation", "org_id", "reconciliation_id"),
        org_fk("reconciliation_id", "reconciliations"),
        org_fk("customer_id", "customers"),
        org_fk("report_row_id", "balance_report_rows"),
    )
    __immutable__ = frozenset({"*"})

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    reconciliation_id: Mapped[int] = mapped_column(BigId)
    status: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[int | None] = mapped_column(BigId)
    report_row_id: Mapped[int | None] = mapped_column(BigId)
    customer_code: Mapped[str] = mapped_column(String(100))
    customer_name: Mapped[str | None] = mapped_column(String(255))
    # Null means that this side has no figure. It never stands for zero.
    report_minor: Mapped[int | None] = mapped_column(BigInteger)
    calculated_minor: Mapped[int | None] = mapped_column(BigInteger)
    difference_minor: Mapped[int | None] = mapped_column(BigInteger)  # Report minus calculated.
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
