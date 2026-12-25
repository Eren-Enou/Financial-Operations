"""Compares a report with the calculated balances of the same date, currency and basis.

A difference is a question, not a verdict. The report, the imported records or the definition
of a balance can each explain it, so everything here is worded as something to look into.
"""

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from functools import cached_property
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import ConflictError, DomainError
from app.modules.audit import service as audit
from app.modules.exceptions.changes import records_version
from app.modules.exceptions.models import FinancialException
from app.modules.exceptions.service import needs_attention
from app.modules.identity.context import Context
from app.modules.imports.csv_reader import read_csv
from app.modules.imports.models import ImportBatch, SourceRecord
from app.modules.imports.templates import suggest_mapping
from app.modules.imports.types import BatchStatus, DateFormat, RowStatus
from app.modules.receivables.ledger import Bucket, Ledger, Totals
from app.modules.receivables.loading import Facts, load_facts
from app.modules.reconciliation.models import (
    BalanceReport,
    BalanceReportRow,
    Reconciliation,
    ReconciliationLine,
)
from app.modules.reconciliation.report import (
    AGING_TEMPLATE,
    BUCKETS,
    AgedBy,
    Basis,
    ReportRowStatus,
    parse_report,
)
from app.modules.records.models import Credit, Customer, Invoice, Payment
from app.modules.records.service import require
from app.money import CURRENCY_EXPONENTS, display

# How far to look for a date on which the two balances agree.
TIMING_WINDOW_DAYS = 7


class LineStatus(StrEnum):
    MATCHED = "matched"
    DIFFERENT = "different"
    NOT_IN_REPORT = "not_in_report"  # There is a balance here, and no row in the report.
    NO_RECORDS = "no_records"  # Known here, but without records on the reporting date.
    UNKNOWN_CUSTOMER = "unknown_customer"  # The report's customer ID isn't imported here.
    DUPLICATE_IN_REPORT = "duplicate_in_report"
    UNREADABLE_IN_REPORT = "unreadable_in_report"


@dataclass(frozen=True, slots=True)
class ReportRequest:
    """What the user says about the file. None of it is guessed."""

    filename: str
    content: bytes
    as_of: date
    currency: str
    basis: Basis
    aged_by: AgedBy
    date_format: DateFormat
    mapping: dict[str, str | None] | None


def balance(totals: Totals, basis: Basis) -> int:
    return totals.outstanding if basis is Basis.OPEN_INVOICES else totals.net


def import_report(ctx: Context, settings: Settings, request: ReportRequest) -> Reconciliation:
    """Keep the report with its rows, and compare it. Creates no accounting record."""
    session = ctx.session
    if request.currency not in CURRENCY_EXPONENTS:
        raise DomainError("unsupported_currency", f"{request.currency} isn't supported.")
    if request.as_of > ctx.today:
        raise DomainError(
            "future_date", "The reporting date is in the future. Choose the date of the report."
        )
    if len(request.content) > settings.max_upload_bytes:
        limit = settings.max_upload_bytes / 1_000_000
        raise DomainError("file_too_large", f"The file is over the {limit:g} MB limit.")
    csv_file = read_csv(request.content, max_rows=settings.max_import_rows)
    mapping = _mapping(csv_file.headers, request.mapping)
    parsed = parse_report(
        csv_file,
        mapping,
        date_format=request.date_format,
        as_of=request.as_of,
        currency=request.currency,
    )

    digest = hashlib.sha256(request.content).hexdigest()
    existing = session.scalars(
        select(BalanceReport).where(
            BalanceReport.file_sha256 == digest,
            BalanceReport.as_of == request.as_of,
            BalanceReport.currency == request.currency,
            BalanceReport.basis == request.basis,
            BalanceReport.aged_by == request.aged_by,
        )
    ).first()
    if existing is not None:
        raise ConflictError(
            "duplicate_report",
            f"This report was already uploaded as {existing.filename}. Open it and compare it "
            "again to use the latest records.",
            {"report_id": existing.id},
        )

    report = BalanceReport(
        filename=request.filename[-255:],
        file_sha256=digest,
        file_size=len(request.content),
        content=request.content,
        encoding=csv_file.encoding,
        headers=csv_file.headers,
        mapping=mapping,
        date_format=request.date_format,
        as_of=request.as_of,
        currency=request.currency,
        basis=request.basis,
        aged_by=request.aged_by,
        notices=[notice.as_dict() for notice in parsed.notices],
        stated_total_minor=parsed.stated_total,
        created_by_id=ctx.user.id,
    )
    session.add(report)
    session.flush()
    session.add_all(
        BalanceReportRow(
            report_id=report.id,
            row_number=row.number,
            raw=row.raw,
            status=row.status,
            issues=[issue.as_dict() for issue in row.issues],
            customer_code=row.code,
            customer_name=row.name,
            balance_minor=row.balance,
            buckets=row.buckets,
        )
        for row in parsed.rows
    )
    session.flush()
    audit.record(
        session,
        actor_id=ctx.user.id,
        action="report.uploaded",
        entity_type="balance_report",
        entity_id=report.id,
        summary=(
            f"Uploaded the aging report {report.filename} as of {report.as_of} "
            f"({len(parsed.rows)} rows)"
        ),
    )
    return compare(ctx, report)


def _mapping(headers: list[str], chosen: dict[str, str | None] | None) -> dict[str, str | None]:
    if chosen is None:
        return suggest_mapping(AGING_TEMPLATE, headers)
    names = {column.name for column in AGING_TEMPLATE.columns}
    if unknown := sorted(chosen.keys() - names):
        raise DomainError("unknown_field", f"Unknown field: {', '.join(unknown)}.")
    if absent := sorted({h for h in chosen.values() if h} - set(headers)):
        raise DomainError("unknown_column", f"The file has no column: {', '.join(absent)}.")
    return {name: chosen.get(name) or None for name in names}


def find_report(session: Session, report_id: int) -> BalanceReport:
    return require(session, BalanceReport, report_id, "That report")


def find_reconciliation(session: Session, reconciliation_id: int) -> Reconciliation:
    return require(session, Reconciliation, reconciliation_id, "That comparison")


# --- Comparing -------------------------------------------------------------------------------


@dataclass(slots=True)
class _Line:
    status: LineStatus
    code: str
    name: str | None
    customer_id: int | None = None
    row: BalanceReportRow | None = None
    report: int | None = None
    calculated: int | None = None

    @property
    def difference(self) -> int | None:
        if self.report is None or self.calculated is None:
            return None
        return self.report - self.calculated


def compare(ctx: Context, report: BalanceReport) -> Reconciliation:
    """Compare the report with the records as they are now. Earlier comparisons stay."""
    session = ctx.session
    basis = Basis(report.basis)
    facts = load_facts(session)
    ledger = facts.ledger(report.as_of)
    calculated = {
        customer_id: totals[report.currency]
        for customer_id, totals in ledger.by_customer.items()
        if report.currency in totals
    }
    customers = {c.code: c for c in session.scalars(select(Customer))}
    rows = list(
        session.scalars(
            select(BalanceReportRow)
            .where(BalanceReportRow.report_id == report.id)
            .order_by(BalanceReportRow.row_number)
        )
    )
    lines = _lines(rows, customers, calculated, basis)
    listed = {line.customer_id for line in lines if line.customer_id is not None}
    zero_not_listed = 0
    by_id = {c.id: c for c in customers.values()}
    for customer_id, totals in calculated.items():
        if customer_id in listed:
            continue
        amount = balance(totals, basis)
        if amount == 0:
            zero_not_listed += 1  # Aging reports leave these out.
            continue
        customer = by_id[customer_id]
        lines.append(
            _Line(
                LineStatus.NOT_IN_REPORT,
                customer.code,
                customer.name,
                customer_id,
                calculated=amount,
            )
        )

    reconciliation = Reconciliation(
        report_id=report.id,
        report_total_minor=sum(line.report for line in lines if line.report is not None),
        # Every customer, also those that can't be compared. So it equals the receivables page.
        calculated_total_minor=sum(balance(t, basis) for t in calculated.values()),
        groups=_groups(lines),
        zero_not_listed=zero_not_listed,
        records_version=records_version(session),
        created_by_id=ctx.user.id,
    )
    session.add(reconciliation)
    session.flush()
    evidence = _Evidence(session, report, facts, ledger, customers, lines)
    session.add_all(
        ReconciliationLine(
            reconciliation_id=reconciliation.id,
            status=line.status,
            customer_id=line.customer_id,
            report_row_id=line.row.id if line.row else None,
            customer_code=line.code,
            customer_name=line.name,
            report_minor=line.report,
            calculated_minor=line.calculated,
            difference_minor=line.difference,
            evidence=evidence.of(line),
        )
        for line in lines
    )
    different = sum(line.status is not LineStatus.MATCHED for line in lines)
    audit.record(
        session,
        actor_id=ctx.user.id,
        action="report.compared",
        entity_type="reconciliation",
        entity_id=reconciliation.id,
        summary=(
            f"Compared {report.filename} with the records as of {report.as_of}: "
            f"{len(lines) - different} customers match, {different} don't or can't be compared"
        ),
    )
    session.flush()
    return reconciliation


def _lines(
    rows: list[BalanceReportRow],
    customers: dict[str, Customer],
    calculated: dict[int, Totals],
    basis: Basis,
) -> list[_Line]:
    lines: list[_Line] = []
    seen: set[str] = set()
    for row in rows:
        if row.status == ReportRowStatus.REPORT_TOTAL or row.customer_code is None:
            continue  # A row without a customer ID is listed with the report's rows.
        code = row.customer_code
        customer = customers.get(code)
        totals = calculated.get(customer.id) if customer else None
        line = _Line(
            LineStatus.UNKNOWN_CUSTOMER,
            code,
            customer.name if customer else row.customer_name,
            customer.id if customer else None,
            row,
            calculated=balance(totals, basis) if totals else None,
        )
        if row.status != ReportRowStatus.USABLE:
            if code in seen:
                continue  # One line per customer. Its rows are listed in the detail.
            line.status = (
                LineStatus.DUPLICATE_IN_REPORT
                if row.status == ReportRowStatus.DUPLICATE
                else LineStatus.UNREADABLE_IN_REPORT
            )
        else:
            line.report = row.balance_minor
            if customer is not None:
                if totals is None:
                    line.status = LineStatus.NO_RECORDS
                elif line.report == line.calculated:
                    line.status = LineStatus.MATCHED
                else:
                    line.status = LineStatus.DIFFERENT
        seen.add(code)
        lines.append(line)
    # A customer with a readable and an unreadable row can't be compared either.
    unreadable = {
        r.customer_code for r in rows if r.status == ReportRowStatus.REJECTED and r.customer_code
    }
    result: dict[str, _Line] = {}
    for line in lines:
        if line.code in unreadable:
            line.status, line.report = LineStatus.UNREADABLE_IN_REPORT, None
        result.setdefault(line.code, line)
    return list(result.values())


def _groups(lines: list[_Line]) -> list[dict[str, Any]]:
    """Sums per status. A missing figure adds nothing, and the group says that it's missing."""
    groups = []
    for status in LineStatus:
        members = [line for line in lines if line.status is status]
        if not members:
            continue
        reported = [line.report for line in members if line.report is not None]
        calculated = [line.calculated for line in members if line.calculated is not None]
        groups.append(
            {
                "status": status.value,
                "customers": len(members),
                "report_minor": sum(reported) if reported else None,
                "calculated_minor": sum(calculated) if calculated else None,
                "difference_minor": sum(reported) - sum(calculated),
            }
        )
    return groups


# --- Explaining ------------------------------------------------------------------------------


class _Evidence:
    """What each calculated balance was made of, and what might explain a difference."""

    def __init__(
        self,
        session: Session,
        report: BalanceReport,
        facts: Facts,
        ledger: Ledger,
        customers: dict[str, Customer],
        lines: list[_Line],
    ) -> None:
        self.report = report
        self.basis = Basis(report.basis)
        self.facts = facts
        self.ledger = ledger
        self.versions = {
            (kind, i): version
            for kind, model in (("invoice", Invoice), ("payment", Payment), ("credit", Credit))
            for i, version in session.execute(select(model.id, model.version))
        }
        self.positions: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for record in self._records():
            self.positions[record["customer_id"]].append(record)
        self.not_imported = _rows_not_imported(session)
        self.exceptions = {
            i: count
            for i, count in session.execute(
                select(FinancialException.customer_id, func.count(FinancialException.id))
                .where(needs_attention())
                .group_by(FinancialException.customer_id)
            )
        }
        self.lines = lines
        self.similar = {code.casefold(): code for code in customers}

    def _money(self, minor: int) -> str:
        return display(minor, self.report.currency)

    def _records(self) -> list[dict[str, Any]]:
        """Every record that adds to a balance in this currency on the reporting date."""
        currency = self.report.currency
        records = []
        for position in self.ledger.invoices:
            invoice = position.invoice
            open_amount = position.outstanding - position.over_applied
            if invoice.currency == currency and open_amount:
                records.append(
                    {
                        "type": "invoice",
                        "id": invoice.id,
                        "label": invoice.number,
                        "customer_id": invoice.customer_id,
                        "version": self.versions[("invoice", invoice.id)],
                        "dated_on": invoice.issued_on.isoformat(),
                        "due_on": invoice.due_on.isoformat() if invoice.due_on else None,
                        "amount_minor": invoice.amount,
                        "open_minor": open_amount,
                    }
                )
        for settled in self.ledger.settlements:
            item = settled.settlement
            open_amount = settled.over_allocated - settled.unapplied
            if item.currency == currency and open_amount:
                records.append(
                    {
                        "type": item.kind.value,
                        "id": item.id,
                        "label": item.external_id,
                        "customer_id": item.customer_id,
                        "version": self.versions[(item.kind.value, item.id)],
                        "dated_on": item.dated_on.isoformat(),
                        "due_on": None,
                        "amount_minor": item.amount,
                        "open_minor": open_amount,
                    }
                )
        return records

    def of(self, line: _Line) -> dict[str, Any]:
        evidence: dict[str, Any] = {"hints": self._hints(line)}
        if line.row is not None and line.row.buckets is not None:
            evidence["report_buckets"] = line.row.buckets
        if line.customer_id is None:
            return evidence
        totals = self.ledger.by_customer.get(line.customer_id, {}).get(self.report.currency)
        evidence["records"] = [
            {k: v for k, v in record.items() if k != "customer_id"}
            for record in self.positions[line.customer_id]
        ]
        if totals is not None:
            evidence["calculated"] = {
                name: getattr(totals, name)
                for name in (
                    "outstanding", "unapplied_payments", "unapplied_credits", "over_applied",
                    "over_allocated", "net",
                )
            }  # fmt: skip
            evidence["calculated_buckets"] = {b.value: totals.buckets[b] for b in Bucket}
        return evidence

    def _hints(self, line: _Line) -> list[dict[str, str]]:
        found = {
            LineStatus.MATCHED: self._matched_hints,
            LineStatus.DIFFERENT: self._difference_hints,
            LineStatus.NOT_IN_REPORT: self._missing_in_report_hints,
            LineStatus.NO_RECORDS: self._no_records_hints,
            LineStatus.UNKNOWN_CUSTOMER: self._unknown_customer_hints,
        }.get(line.status, lambda _line: [])(line)
        if line.status is not LineStatus.MATCHED:
            found += self._data_hints(line)
        return [{"code": code, "text": text} for code, text in found]

    def _matched_hints(self, line: _Line) -> list[tuple[str, str]]:
        """Equal totals can still hide a due date that differs."""
        if not self.buckets_comparable or line.row is None or line.row.buckets is None:
            return []
        assert line.customer_id is not None
        totals = self.ledger.by_customer[line.customer_id][self.report.currency]
        differing = [
            b
            for b in BUCKETS
            if line.row.buckets.get(b) is not None
            and line.row.buckets[b] != totals.buckets[Bucket(b)]
        ]
        if not differing:
            return []
        return [
            (
                "aging_differs",
                "The balance agrees, but the aging differs. A due date may be missing or "
                "different in one of the systems.",
            )
        ]

    @property
    def buckets_comparable(self) -> bool:
        return self.basis is Basis.OPEN_INVOICES and self.report.aged_by == AgedBy.DUE_DATE

    def _difference_hints(self, line: _Line) -> list[tuple[str, str]]:
        assert line.customer_id is not None and line.difference is not None
        currency, hints = self.report.currency, []
        totals = self.ledger.by_customer[line.customer_id][currency]
        other = Basis.NET if self.basis is Basis.OPEN_INVOICES else Basis.OPEN_INVOICES
        if line.report == balance(totals, other):
            meaning = (
                "after unapplied payments and credits are taken off"
                if other is Basis.NET
                else "before unapplied payments and credits are taken off"
            )
            hints.append(
                (
                    "other_definition",
                    f"The report equals the balance here {meaning}. It may define the balance "
                    "differently from what you chose.",
                )
            )
        if day := self._day_that_agrees(line):
            hints.append(
                (
                    "timing",
                    f"On {day}, the balance here equals the report. The report may include or "
                    "leave out records of a few days, which is a timing difference.",
                )
            )
        hints += self._records_of_that_size(line)
        if not hints:
            hints.append(
                (
                    "unexplained",
                    "No single record, date or definition explains this amount. Compare the "
                    "records below with the customer's transactions in the accounting system.",
                )
            )
        return hints

    def _day_that_agrees(self, line: _Line) -> date | None:
        """The nearest date on which the balance here equals the report, if there is one."""
        assert line.customer_id is not None
        for day, by_customer in self._nearby_days.items():
            totals = by_customer.get(line.customer_id, {}).get(self.report.currency)
            if totals is not None and balance(totals, self.basis) == line.report:
                return day
        return None

    @cached_property
    def _nearby_days(self) -> dict[date, dict[int, dict[str, Totals]]]:
        """Balances around the reporting date, of the customers that differ. Nearest first."""
        differing = {
            line.customer_id
            for line in self.lines
            if line.status is LineStatus.DIFFERENT and line.customer_id is not None
        }
        facts = self.facts.of_customers(differing)
        days = [
            self.report.as_of + timedelta(days=sign * distance)
            for distance in range(1, TIMING_WINDOW_DAYS + 1)
            for sign in (1, -1)
        ]
        return {day: facts.ledger(day).by_customer for day in days}

    def _records_of_that_size(self, line: _Line) -> list[tuple[str, str]]:
        """Records for exactly the difference. One of them may be on one side only."""
        assert line.customer_id is not None and line.difference is not None
        size, currency = abs(line.difference), self.report.currency
        # More here than in the report points at an invoice. Less points at money received.
        if line.difference < 0:
            names = [
                f"invoice {p.invoice.number}"
                for p in self.ledger.invoices
                if p.invoice.customer_id == line.customer_id
                and p.invoice.currency == currency
                and size in (p.invoice.amount, p.outstanding)
                and p.outstanding > 0
            ]
            where = "It may be missing, paid or voided in the accounting system."
        else:
            names = [
                f"{s.settlement.kind} {s.settlement.external_id}"
                for s in self.ledger.settlements
                if s.settlement.customer_id == line.customer_id
                and s.settlement.currency == currency
                and size in (s.settlement.amount, s.unapplied)
            ]
            where = "The accounting system may not have it, or may not have applied it."
        if not names:
            return []
        if len(names) == 1:
            text = f"{names[0][0].upper()}{names[0][1:]} is for {self._money(size)}. {where}"
        else:
            listed = ", ".join(names[:5]) + (" and others" if len(names) > 5 else "")
            text = (
                f"{len(names)} records here are for {self._money(size)} each: {listed}. "
                f"For one of them: {where[0].lower()}{where[1:]}"
            )
        return [("record_of_that_size", text)]

    def _missing_in_report_hints(self, line: _Line) -> list[tuple[str, str]]:
        twin = self._same_name(line, LineStatus.UNKNOWN_CUSTOMER)
        if twin and twin.row:
            return [
                (
                    "same_name",
                    f"Row {twin.row.row_number} of the report has the same name under the ID "
                    f"{twin.code}. Names aren't used to match. Check which ID is right.",
                )
            ]
        return [
            (
                "not_in_report",
                "The report may leave this customer out, may use another customer ID, or may "
                "show a zero balance by leaving out the row.",
            )
        ]

    def _same_name(self, line: _Line, status: LineStatus) -> _Line | None:
        """The only line with that status and this name. A pointer for people, never a match."""
        name = (line.name or "").strip().casefold()
        found = [
            other
            for other in self.lines
            if other.status is status and (other.name or "").strip().casefold() == name
        ]
        return found[0] if name and len(found) == 1 else None

    def _no_records_hints(self, line: _Line) -> list[tuple[str, str]]:
        if line.report == 0:
            return [("no_records", "Nothing is recorded here, and the report shows zero.")]
        return [
            (
                "no_records",
                f"This customer has no records in {self.report.currency} here on or before "
                f"{self.report.as_of}. Their invoices may not be imported yet.",
            )
        ]

    def _unknown_customer_hints(self, line: _Line) -> list[tuple[str, str]]:
        similar = self.similar.get(line.code.casefold())
        if similar:
            return [
                (
                    "similar_id",
                    f"The ID {similar} here differs only in upper and lower case. IDs must match "
                    "exactly.",
                )
            ]
        if twin := self._same_name(line, LineStatus.NOT_IN_REPORT):
            return [
                (
                    "same_name",
                    f"The customer {twin.code} here has the same name and isn't in the report. "
                    "Names aren't used to match. Check which ID is right.",
                )
            ]
        return [
            (
                "unknown_customer",
                "No customer with this ID is imported here. Import the customer and their "
                "records, or check the ID.",
            )
        ]

    def _data_hints(self, line: _Line) -> list[tuple[str, str]]:
        """Known gaps in the records here."""
        hints = []
        if batches := self.not_imported.get(line.code):
            count = sum(batches.values())
            files = ", ".join(str(i) for i in sorted(batches))
            hints.append(
                (
                    "rows_not_imported",
                    f"{count} row{'' if count == 1 else 's'} for this customer in import {files} "
                    f"{'was' if count == 1 else 'were'} rejected or left as a conflict, so "
                    "records may be missing or out of date here.",
                )
            )
        count = self.exceptions.get(line.customer_id, 0) if line.customer_id else 0
        if count:
            hints.append(
                (
                    "open_exceptions",
                    f"{count} open exception{'' if count == 1 else 's'} "
                    f"{'concerns' if count == 1 else 'concern'} this customer.",
                )
            )
        return hints


def _rows_not_imported(session: Session) -> dict[str, dict[int, int]]:
    """Per customer ID, the rejected and conflicting rows of each committed import."""
    found: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for batch_id, mapping, raw in session.execute(
        select(ImportBatch.id, ImportBatch.mapping, SourceRecord.raw)
        .join(SourceRecord, SourceRecord.batch_id == ImportBatch.id)
        .where(
            ImportBatch.status == BatchStatus.COMMITTED,
            SourceRecord.status.in_([RowStatus.REJECTED, RowStatus.CONFLICT]),
        )
    ):
        code = raw.get(mapping.get("customer_id") or "", "").strip()
        if code:
            found[code][batch_id] += 1
    return found
