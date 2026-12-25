"""Decides what each row of a file would do, and does it when asked.

Planning reads the database and writes nothing, so the preview and the commit run the same
code. The policy, in short:

* A row that matches a stored record is already imported. Nothing happens.
* A row that disagrees with a stored record is a conflict. It is reported, and the stored
  record stays as it is.
* Two equal rows in one file are two records, because the source system says that it holds
  both. The exception rules flag them for review.
"""

import hashlib
import json
from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.identity.models import Organization
from app.modules.imports.cells import RowReader, raw_row
from app.modules.imports.csv_reader import CsvRow
from app.modules.imports.matching import InvoiceIndex, link_pending_allocations, number_key
from app.modules.imports.models import SourceRecord
from app.modules.imports.templates import TEMPLATES
from app.modules.imports.types import (
    DateFormat,
    Issue,
    RecordType,
    RowStatus,
    Severity,
    UnresolvedReason,
)
from app.modules.records.models import Allocation, Credit, Customer, Invoice, Payment
from app.money import display


@dataclass(slots=True)
class PlannedRow:
    number: int
    raw: dict[str, str]
    issues: list[Issue]
    status: RowStatus = RowStatus.ACCEPTED
    entity_type: str | None = None
    entity_id: int | None = None

    @property
    def has_errors(self) -> bool:
        return any(issue.severity is Severity.ERROR for issue in self.issues)

    def refuse(self, issue: Issue, status: RowStatus = RowStatus.REJECTED) -> None:
        self.issues.append(issue)
        self.status = status

    def mark_existing(self, entity_type: str, entity_id: int) -> None:
        self.status = RowStatus.ALREADY_IMPORTED
        self.entity_type, self.entity_id = entity_type, entity_id


class Planner(ABC):
    record_type: RecordType

    def __init__(
        self,
        session: Session,
        org: Organization,
        mapping: dict[str, str | None],
        date_format: DateFormat,
    ) -> None:
        self.session = session
        self.org = org
        self.mapping = mapping
        self.date_format = date_format
        self.template = TEMPLATES[self.record_type]

    def plan(self, headers: list[str], csv_rows: list[CsvRow]) -> list[PlannedRow]:
        rows = []
        for csv_row in csv_rows:
            raw, issues = raw_row(headers, csv_row.cells)
            rows.append(PlannedRow(csv_row.number, raw, issues))

        unmapped = [
            column.label
            for column in self.template.columns
            if column.required and not self.mapping.get(column.name)
        ]
        if unmapped:
            issue = Issue("column_not_mapped", f"No column is chosen for: {', '.join(unmapped)}.")
            for row in rows:
                row.refuse(issue)
            return rows

        self._plan(rows)
        for row in rows:
            if row.has_errors and row.status is RowStatus.ACCEPTED:
                row.status = RowStatus.REJECTED
        return rows

    def reader(self, row: PlannedRow) -> RowReader:
        return RowReader(row.raw, self.template, self.mapping, self.date_format, row.issues)

    @abstractmethod
    def _plan(self, rows: list[PlannedRow]) -> None:
        """Set each row's issues and status, and remember what accepted rows would create."""

    @abstractmethod
    def apply(self, sources: dict[int, SourceRecord]) -> dict[str, Any]:
        """Create the records of accepted rows. Returns extra facts for the audit event."""


def _customers_by_code(session: Session) -> dict[str, Customer]:
    return {customer.code: customer for customer in session.scalars(select(Customer))}


def _read_customer(reader: RowReader, customers: dict[str, Customer]) -> Customer | None:
    code = reader.text("customer_id", required=True, max_length=100)
    if code is None:
        return None
    customer = customers.get(code)
    if customer is None:
        reader.error(
            "customer_id",
            "unknown_customer",
            f"Customer {code!r} isn't in this organization. Import customers first.",
        )
    return customer


def _show(value: Any) -> str:
    return "blank" if value is None else str(value)


def _conflict(what: str, differences: list[tuple[str, Any, Any]]) -> Issue:
    listed = "; ".join(
        f"{label} is {_show(stored)} here and {_show(new)} in the file"
        for label, stored, new in differences
    )
    return Issue(
        "conflicts_with_existing",
        f"{what} was imported before with different values: {listed}. "
        "The stored record was not changed.",
    )


# --- Customers -------------------------------------------------------------------------------


class CustomerPlanner(Planner):
    record_type = RecordType.CUSTOMERS

    def _plan(self, rows: list[PlannedRow]) -> None:
        self._new: list[tuple[PlannedRow, dict[str, Any]]] = []
        existing = _customers_by_code(self.session)
        first_row: dict[str, int] = {}
        for row in rows:
            reader = self.reader(row)
            values = {
                "code": reader.text("customer_id", required=True, max_length=100),
                "name": reader.text("customer_name", required=True),
                "email": reader.text("email", max_length=320),
                "phone": reader.text("phone", max_length=60),
                "payment_terms_days": reader.whole_number("payment_terms_days", maximum=365),
            }
            if row.has_errors:
                continue
            code = str(values["code"])
            if code in first_row:
                row.refuse(
                    Issue(
                        "duplicate_in_file",
                        f"Customer {code!r} is already on row {first_row[code]} of this file.",
                        field="customer_id",
                    )
                )
                continue
            first_row[code] = row.number
            stored = existing.get(code)
            if stored is None:
                self._new.append((row, values))
                continue
            differences = [
                (label, getattr(stored, name), values[name])
                for name, label in (
                    ("name", "the name"),
                    ("email", "the email"),
                    ("phone", "the phone number"),
                    ("payment_terms_days", "payment terms"),
                )
                if getattr(stored, name) != values[name]
            ]
            if differences:
                row.refuse(_conflict(f"Customer {code}", differences), RowStatus.CONFLICT)
                row.entity_type, row.entity_id = "customer", stored.id
            else:
                row.mark_existing("customer", stored.id)

    def apply(self, sources: dict[int, SourceRecord]) -> dict[str, Any]:
        created = []
        for row, values in self._new:
            customer = Customer(**values, source_record_id=sources[row.number].id)
            self.session.add(customer)
            created.append((row, customer))
        self.session.flush()
        for row, customer in created:
            row.entity_type, row.entity_id = "customer", customer.id
        return {"customers_created": len(created)}


# --- Invoices --------------------------------------------------------------------------------


@dataclass(slots=True)
class _NewInvoice:
    row: PlannedRow
    customer_id: int
    number: str
    issued_on: date
    due_on: date | None
    amount: int
    currency: str
    memo: str | None
    fingerprint: str
    occurrence: int


def _fingerprint(*parts: Any) -> str:
    text = json.dumps([str(part) if part is not None else None for part in parts])
    return hashlib.sha256(text.encode()).hexdigest()


class InvoicePlanner(Planner):
    record_type = RecordType.INVOICES

    def _plan(self, rows: list[PlannedRow]) -> None:
        self._new: list[_NewInvoice] = []
        customers = _customers_by_code(self.session)
        stored = self.session.execute(
            select(
                Invoice.id,
                Invoice.customer_id,
                Invoice.number,
                Invoice.issued_on,
                Invoice.due_on,
                Invoice.amount_minor,
                Invoice.currency,
                Invoice.fingerprint,
            ).order_by(Invoice.occurrence, Invoice.id)
        ).all()
        stored_by_content: dict[str, list[Any]] = defaultdict(list)
        stored_by_number: dict[tuple[int, str], list[Any]] = defaultdict(list)
        for record in stored:
            stored_by_content[record.fingerprint].append(record)
            stored_by_number[(record.customer_id, record.number.casefold())].append(record)

        parsed: list[_NewInvoice] = []
        occurrences: Counter[str] = Counter()
        matched: set[int] = set()
        for row in rows:
            invoice = self._read(row, customers)
            if invoice is None:
                continue
            invoice.occurrence = occurrences[invoice.fingerprint]
            occurrences[invoice.fingerprint] += 1
            same = stored_by_content[invoice.fingerprint]
            if invoice.occurrence < len(same):
                match = same[invoice.occurrence]
                matched.add(match.id)
                row.mark_existing("invoice", match.id)
            parsed.append(invoice)

        by_number: dict[tuple[int, str], list[_NewInvoice]] = defaultdict(list)
        for invoice in parsed:
            by_number[(invoice.customer_id, invoice.number.casefold())].append(invoice)
        for key, group in by_number.items():
            # A stored invoice with this number that no row accounts for was probably edited in
            # the source system. Importing the new version too would count it twice.
            unaccounted = [s for s in stored_by_number[key] if s.id not in matched]
            for invoice in group:
                if invoice.row.status is not RowStatus.ACCEPTED:
                    continue
                if unaccounted:
                    old = unaccounted[0]
                    invoice.row.refuse(
                        _conflict(f"Invoice {invoice.number}", self._differences(old, invoice)),
                        RowStatus.CONFLICT,
                    )
                    invoice.row.entity_type, invoice.row.entity_id = "invoice", old.id
                    continue
                if len(group) > 1:
                    others = [str(o.row.number) for o in group if o is not invoice]
                    invoice.row.issues.append(
                        Issue(
                            "repeated_invoice_number",
                            f"Invoice number {invoice.number} is also on row "
                            f"{', '.join(others)}. Each is imported and flagged for review.",
                            Severity.WARNING,
                            "invoice_number",
                        )
                    )
                self._new.append(invoice)

    def _read(self, row: PlannedRow, customers: dict[str, Customer]) -> _NewInvoice | None:
        reader = self.reader(row)
        number = reader.text("invoice_number", required=True, max_length=100)
        customer = _read_customer(reader, customers)
        issued_on = reader.date("invoice_date", required=True)
        due_on = reader.date("due_date")
        currency = reader.currency(self.org.base_currency)
        amount = reader.amount("amount", currency, required=True)
        memo = reader.text("memo", max_length=500)
        if (
            row.has_errors
            or number is None
            or customer is None
            or issued_on is None
            or currency is None
            or amount is None
        ):
            row.status = RowStatus.REJECTED
            return None
        if due_on is None:
            reader.warn(
                "due_date",
                "missing_due_date",
                "Due date is missing. The invoice is imported, but it can't be aged.",
            )
        elif due_on < issued_on:
            reader.warn("due_date", "due_before_issue", "The due date is before the invoice date.")
        return _NewInvoice(
            row=row,
            customer_id=customer.id,
            number=number,
            issued_on=issued_on,
            due_on=due_on,
            amount=amount,
            currency=currency,
            memo=memo,
            fingerprint=_fingerprint(customer.id, number, issued_on, due_on, amount, currency),
            occurrence=0,
        )

    @staticmethod
    def _differences(stored: Any, new: _NewInvoice) -> list[tuple[str, Any, Any]]:
        pairs = [
            ("the number", stored.number, new.number),
            ("the invoice date", stored.issued_on, new.issued_on),
            ("the due date", stored.due_on, new.due_on),
            (
                "the amount",
                display(stored.amount_minor, stored.currency),
                display(new.amount, new.currency),
            ),
        ]
        return [pair for pair in pairs if pair[1] != pair[2]]

    def apply(self, sources: dict[int, SourceRecord]) -> dict[str, Any]:
        created = []
        for new in self._new:
            invoice = Invoice(
                customer_id=new.customer_id,
                number=new.number,
                number_key=number_key(new.number),
                issued_on=new.issued_on,
                due_on=new.due_on,
                amount_minor=new.amount,
                currency=new.currency,
                memo=new.memo,
                fingerprint=new.fingerprint,
                occurrence=new.occurrence,
                source_record_id=sources[new.row.number].id,
            )
            self.session.add(invoice)
            created.append((new.row, invoice))
        self.session.flush()
        for row, invoice in created:
            row.entity_type, row.entity_id = "invoice", invoice.id
        linked = link_pending_allocations(self.session)
        self.session.flush()
        return {
            "invoices_created": len(created),
            "allocations_linked": [allocation.id for allocation in linked],
        }


# --- Payments and credits --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Line:
    """An amount applied to an invoice, as the file states it."""

    reference: str
    amount: int
    applied_on: date

    @property
    def key(self) -> tuple[str, int, date]:
        return (self.reference.casefold(), self.amount, self.applied_on)


@dataclass(slots=True)
class _SettlementRow:
    row: PlannedRow
    customer_id: int
    dated_on: date
    amount: int
    currency: str
    extras: dict[str, str | None]
    line: _Line | None

    @property
    def header(self) -> tuple[Any, ...]:
        return (self.customer_id, self.dated_on, self.amount, self.currency)


@dataclass(slots=True)
class _NewSettlement:
    external_id: str
    rows: list[_SettlementRow]
    existing_id: int | None
    new_lines: list[tuple[_SettlementRow, _Line, int | None, UnresolvedReason | None]] = field(
        default_factory=list
    )


_UNRESOLVED_TEXT = {
    UnresolvedReason.INVOICE_NOT_FOUND: "no invoice with that number is imported yet",
    UnresolvedReason.OTHER_CUSTOMER: "that number belongs to another customer's invoice",
    UnresolvedReason.AMBIGUOUS: "this customer has several invoices with that number",
    UnresolvedReason.CURRENCY_MISMATCH: "the invoice is in another currency",
}


class SettlementPlanner(Planner):
    """Payments and credits: both arrive once and are applied to any number of invoices."""

    entity_type: str
    id_field: str
    date_field: str
    amount_field: str
    extra_fields: tuple[str, ...]

    def _plan(self, rows: list[PlannedRow]) -> None:
        self._new: list[_NewSettlement] = []
        customers = _customers_by_code(self.session)
        self._index = InvoiceIndex.load(self.session)
        groups: dict[str, list[tuple[PlannedRow, _SettlementRow | None]]] = defaultdict(list)
        for row in rows:
            reader = self.reader(row)
            external_id = reader.text(self.id_field, required=True, max_length=100)
            parsed = self._read(row, reader, customers)
            if external_id is not None:
                groups[external_id].append((row, parsed))

        stored = self._load_stored()
        for external_id, group in groups.items():
            self._plan_group(external_id, group, stored.get(external_id))

    def _read(
        self, row: PlannedRow, reader: RowReader, customers: dict[str, Customer]
    ) -> _SettlementRow | None:
        customer = _read_customer(reader, customers)
        dated_on = reader.date(self.date_field, required=True)
        currency = reader.currency(self.org.base_currency)
        amount = reader.amount(self.amount_field, currency, required=True)
        extras = {name: reader.text(name) for name in self.extra_fields}
        reference = reader.text("invoice_number", max_length=100)
        applied = reader.amount("applied_amount", currency)
        applied_on = reader.date("applied_date")

        if not row.has_errors:
            if reference is not None and applied is None:
                reader.error(
                    "applied_amount",
                    "missing_value",
                    f"Applied amount is missing for invoice {reference}. It isn't assumed.",
                )
            elif reference is None and (applied is not None or applied_on is not None):
                reader.error(
                    "invoice_number",
                    "missing_value",
                    "An applied amount or date needs an invoice number.",
                )
        if (
            row.has_errors
            or customer is None
            or dated_on is None
            or currency is None
            or amount is None
        ):
            row.status = RowStatus.REJECTED
            return None
        line = None
        if reference is not None and applied is not None:
            line = _Line(reference, applied, applied_on or dated_on)
        return _SettlementRow(row, customer.id, dated_on, amount, currency, extras, line)

    def _plan_group(
        self,
        external_id: str,
        group: list[tuple[PlannedRow, _SettlementRow | None]],
        stored: tuple[Payment | Credit, list[Allocation]] | None,
    ) -> None:
        name = f"{self.entity_type.capitalize()} {external_id}"
        parsed = [item for _, item in group if item is not None]
        if len(parsed) < len(group):
            for item in parsed:
                item.row.refuse(
                    Issue(
                        "group_rejected",
                        f"Another row of {name} has errors, so none of it is imported.",
                    )
                )
            return

        if len({item.header for item in parsed}) > 1:
            for item in parsed:
                item.row.refuse(
                    Issue(
                        "inconsistent_rows",
                        f"The rows of {name} disagree on the customer, date, amount or currency. "
                        "They must repeat the same values.",
                        field=self.id_field,
                    )
                )
            return

        first = parsed[0]
        plan = _NewSettlement(external_id, parsed, existing_id=None)
        stored_lines: Counter[tuple[str, int, date]] = Counter()
        if stored is not None:
            record, allocations = stored
            plan.existing_id = record.id
            stored_lines = Counter(
                (a.invoice_reference.casefold(), a.amount_minor, a.applied_on) for a in allocations
            )
            differences = self._differences(record, first)
            file_lines = Counter(item.line.key for item in parsed if item.line)
            missing = stored_lines - file_lines
            has_new = bool(file_lines - stored_lines)
            if not differences and missing and has_new:
                # Applied elsewhere since: adding the new line would apply the money twice.
                differences = [
                    (
                        "its applied invoices",
                        ", ".join(sorted({key[0].upper() for key in stored_lines})),
                        ", ".join(sorted({key[0].upper() for key in file_lines})),
                    )
                ]
            if differences:
                for item in parsed:
                    item.row.refuse(_conflict(name, differences), RowStatus.CONFLICT)
                    item.row.entity_type, item.row.entity_id = self.entity_type, record.id
                return

        for item in parsed:
            if item.line is None:
                if plan.existing_id is not None:
                    item.row.mark_existing(self.entity_type, plan.existing_id)
                continue
            if stored_lines[item.line.key] > 0:
                stored_lines[item.line.key] -= 1
                assert plan.existing_id is not None
                item.row.mark_existing(self.entity_type, plan.existing_id)
                continue
            invoice_id, reason = self._index.resolve(
                item.customer_id, item.currency, item.line.reference
            )
            if reason is not None:
                item.row.issues.append(
                    Issue(
                        reason.value,
                        f"Invoice {item.line.reference} can't be matched: "
                        f"{_UNRESOLVED_TEXT[reason]}. The {self.entity_type} is imported and "
                        "this amount stays unapplied.",
                        Severity.WARNING,
                        "invoice_number",
                    )
                )
            if plan.existing_id is not None:
                item.row.issues.append(
                    Issue(
                        "adds_to_existing",
                        f"{name} is already imported. This adds the amount applied to "
                        f"{item.line.reference}.",
                        Severity.INFO,
                    )
                )
            plan.new_lines.append((item, item.line, invoice_id, reason))

        applied = sum(item.line.amount for item in parsed if item.line)
        if applied > first.amount:
            first.row.issues.append(
                Issue(
                    "over_allocated",
                    f"The applied amounts ({display(applied, first.currency)}) exceed {name} "
                    f"({display(first.amount, first.currency)}). It is imported and flagged.",
                    Severity.WARNING,
                    "applied_amount",
                )
            )
        if plan.existing_id is None or plan.new_lines:
            self._new.append(plan)

    def _differences(
        self, stored: Payment | Credit, new: _SettlementRow
    ) -> list[tuple[str, Any, Any]]:
        stored_on = stored.received_on if isinstance(stored, Payment) else stored.issued_on
        customer_matches = stored.customer_id == new.customer_id
        pairs = [
            ("the customer", "one", "one" if customer_matches else "another"),
            ("the date", stored_on, new.dated_on),
            (
                "the amount",
                display(stored.amount_minor, stored.currency),
                display(new.amount, new.currency),
            ),
        ]
        return [pair for pair in pairs if pair[1] != pair[2]]

    def _load_stored(self) -> dict[str, tuple[Payment | Credit, list[Allocation]]]:
        owner = self._allocation_owner()
        lines: dict[int, list[Allocation]] = defaultdict(list)
        for allocation in self.session.scalars(select(Allocation).where(owner.is_not(None))):
            lines[getattr(allocation, owner.key)].append(allocation)
        return {r.external_id: (r, lines[r.id]) for r in self._stored_records()}

    @abstractmethod
    def _allocation_owner(self) -> Any: ...

    @abstractmethod
    def _stored_records(self) -> Sequence[Payment | Credit]: ...

    @abstractmethod
    def _build(self, plan: _NewSettlement, source_record_id: int) -> Payment | Credit: ...

    def apply(self, sources: dict[int, SourceRecord]) -> dict[str, Any]:
        records: list[tuple[_NewSettlement, Payment | Credit]] = []
        for plan in self._new:
            if plan.existing_id is None:
                record = self._build(plan, sources[plan.rows[0].row.number].id)
                self.session.add(record)
                records.append((plan, record))
        self.session.flush()
        ids = {plan.external_id: record.id for plan, record in records}

        allocation_count = 0
        for plan in self._new:
            owner_id = plan.existing_id or ids[plan.external_id]
            for item, line, invoice_id, reason in plan.new_lines:
                self.session.add(
                    Allocation(
                        **{self._allocation_owner().key: owner_id},
                        invoice_id=invoice_id,
                        invoice_reference=line.reference,
                        unresolved_reason=reason,
                        amount_minor=line.amount,
                        applied_on=line.applied_on,
                        source_record_id=sources[item.row.number].id,
                    )
                )
                allocation_count += 1
            for item in plan.rows:
                if item.row.status is RowStatus.ACCEPTED:
                    item.row.entity_type, item.row.entity_id = self.entity_type, owner_id
        self.session.flush()
        return {
            f"{self.entity_type}s_created": len(records),
            "allocations_created": allocation_count,
        }


class PaymentPlanner(SettlementPlanner):
    record_type = RecordType.PAYMENTS
    entity_type = "payment"
    id_field = "payment_id"
    date_field = "payment_date"
    amount_field = "payment_amount"
    extra_fields = ("method", "reference")

    def _allocation_owner(self) -> Any:
        return Allocation.payment_id

    def _stored_records(self) -> Sequence[Payment]:
        return self.session.scalars(select(Payment)).all()

    def _build(self, plan: _NewSettlement, source_record_id: int) -> Payment:
        first = plan.rows[0]
        return Payment(
            external_id=plan.external_id,
            customer_id=first.customer_id,
            received_on=first.dated_on,
            amount_minor=first.amount,
            currency=first.currency,
            method=first.extras["method"],
            reference=first.extras["reference"],
            source_record_id=source_record_id,
        )


class CreditPlanner(SettlementPlanner):
    record_type = RecordType.CREDITS
    entity_type = "credit"
    id_field = "credit_id"
    date_field = "credit_date"
    amount_field = "credit_amount"
    extra_fields = ("reason",)

    def _allocation_owner(self) -> Any:
        return Allocation.credit_id

    def _stored_records(self) -> Sequence[Credit]:
        return self.session.scalars(select(Credit)).all()

    def _build(self, plan: _NewSettlement, source_record_id: int) -> Credit:
        first = plan.rows[0]
        return Credit(
            external_id=plan.external_id,
            customer_id=first.customer_id,
            issued_on=first.dated_on,
            amount_minor=first.amount,
            currency=first.currency,
            reason=first.extras["reason"],
            source_record_id=source_record_id,
        )


PLANNERS: dict[RecordType, type[Planner]] = {
    planner.record_type: planner
    for planner in (CustomerPlanner, InvoicePlanner, PaymentPlanner, CreditPlanner)
}
