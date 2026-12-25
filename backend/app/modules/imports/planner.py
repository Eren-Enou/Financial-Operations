"""Decides what each row of a file would do, and does it when asked.

Planning reads the database and writes nothing, so the preview and the commit run the same
code. The policy, in short:

* A row that matches a stored record is already imported. Nothing happens.
* A row that disagrees with a stored record is a conflict. The stored record stays as it is,
  unless a person accepts the difference as a correction. The planner proposes one only when
  it's certain which record changed. Otherwise it says why it can't.
* Two equal rows in one file are two records, because the source system says that it holds
  both. The exception rules flag them for review.
"""

import hashlib
import json
from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.identity.models import Organization
from app.modules.imports.cells import RowReader, raw_row
from app.modules.imports.corrections import (
    Change,
    Line,
    NewLine,
    Proposal,
    apply_proposals,
    corrections_by_record,
    invoice_snapshot,
    older_file_caution,
    settlement_snapshot,
    superseded_caution,
)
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
from app.modules.records.models import (
    Allocation,
    Credit,
    Customer,
    Invoice,
    Payment,
    RecordCorrection,
)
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

    def point_at(self, entity_type: str, entity_id: int) -> None:
        self.entity_type, self.entity_id = entity_type, entity_id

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
        batch_id: int = 0,
    ) -> None:
        self.session = session
        self.org = org
        self.mapping = mapping
        self.date_format = date_format
        self.batch_id = batch_id
        self.template = TEMPLATES[self.record_type]
        self.proposals: dict[str, Proposal] = {}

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

    def is_mapped(self, field: str) -> bool:
        """Without a column, a file says nothing about a field. That isn't the same as blank."""
        return bool(self.mapping.get(field))

    def correct(
        self,
        proposals: Iterable[Proposal],
        sources: dict[int, SourceRecord],
        *,
        actor_id: int,
        reason: str,
    ) -> tuple[list[RecordCorrection], list[int]]:
        """Apply accepted proposals. Returns them, and the allocations that found an invoice."""
        applied = apply_proposals(
            self.session,
            proposals,
            sources,
            batch_id=self.batch_id,
            actor_id=actor_id,
            reason=reason,
        )
        linked = link_pending_allocations(self.session) if applied else []
        self.session.flush()
        return applied, [allocation.id for allocation in linked]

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


def _read_reversal(
    reader: RowReader, field: str, starts_on: date | None, record: str
) -> date | None:
    reversed_on = reader.date(field)
    if reversed_on and starts_on and reversed_on < starts_on:
        reader.error(
            field, "reversed_before_start", f"The {record} can't be voided before its own date."
        )
    return reversed_on


Differences = list[tuple[str, Any, Any]]


def _changes(pairs: Differences) -> list[Change]:
    def text(value: Any) -> str | None:
        return None if value is None else str(value)

    return [Change(label, text(old), text(new)) for label, old, new in pairs if old != new]


def _conflict(what: str, changes: list[Change], blocked: str | None = None) -> Issue:
    listed = "; ".join(
        f"{c.label.lower()} is {c.before or 'blank'} here and {c.after or 'blank'} in the file"
        for c in changes
    )
    return Issue(
        "conflicts_with_existing" if blocked is None else "conflict_not_correctable",
        f"{what} was imported before with different values: {listed}. "
        + (blocked or "Nothing changes unless you accept this correction."),
    )


def _similar_id_warning(field: str, what: str, new: str, stored: str) -> Issue:
    return Issue(
        "similar_id",
        f"{what} {new!r} and {stored!r}, which is already imported, differ only in upper and "
        "lower case. They are kept as two. Check that they aren't the same.",
        Severity.WARNING,
        field,
    )


# --- Customers -------------------------------------------------------------------------------


class CustomerPlanner(Planner):
    record_type = RecordType.CUSTOMERS

    def _plan(self, rows: list[PlannedRow]) -> None:
        self._new: list[tuple[PlannedRow, dict[str, Any]]] = []
        existing = _customers_by_code(self.session)
        similar = {code.casefold(): code for code in existing}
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
                if code.casefold() in similar:
                    row.issues.append(
                        _similar_id_warning(
                            "customer_id", "Customer IDs", code, similar[code.casefold()]
                        )
                    )
                self._new.append((row, values))
                continue
            changes = _changes(
                [
                    (label, getattr(stored, name), values[name])
                    for name, label in (
                        ("name", "Name"),
                        ("email", "Email"),
                        ("phone", "Phone number"),
                        ("payment_terms_days", "Payment terms"),
                    )
                ]
            )
            if changes:
                blocked = "The stored record was not changed. Customer details can't be corrected."
                row.refuse(_conflict(f"Customer {code}", changes, blocked), RowStatus.CONFLICT)
                row.point_at("customer", stored.id)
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
            row.point_at("customer", customer.id)
        return {"customers_created": len(created)}


# --- Invoices --------------------------------------------------------------------------------


@dataclass(slots=True)
class _NewInvoice:
    """An invoice as a row states it. Its fields are named like the stored record's."""

    row: PlannedRow
    customer_id: int
    number: str
    issued_on: date
    due_on: date | None
    amount_minor: int
    currency: str
    memo: str | None
    reversed_on: date | None
    fingerprint: str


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
                Invoice.memo,
                Invoice.reversed_on,
                Invoice.fingerprint,
                Invoice.occurrence,
                Invoice.version,
                Invoice.source_record_id,
            ).order_by(Invoice.occurrence, Invoice.id)
        ).all()
        by_content: dict[str, list[Any]] = defaultdict(list)
        by_number: dict[tuple[int, str], list[Any]] = defaultdict(list)
        owners: dict[str, set[int]] = defaultdict(set)
        self._next_occurrence: Counter[str] = Counter()
        for record in stored:
            by_content[record.fingerprint].append(record)
            by_number[(record.customer_id, record.number.casefold())].append(record)
            owners[record.number.casefold()].add(record.customer_id)
            self._next_occurrence[record.fingerprint] = max(
                self._next_occurrence[record.fingerprint], record.occurrence + 1
            )
        self._history = corrections_by_record(self.session, "invoice")

        groups: dict[tuple[int, str], list[_NewInvoice]] = defaultdict(list)
        for row in rows:
            invoice = self._read(row, customers)
            if invoice is not None:
                groups[(invoice.customer_id, invoice.number.casefold())].append(invoice)
        for key, group in groups.items():
            self._plan_number(group, by_number[key], by_content)
        for invoice in self._new:
            if owners[invoice.number.casefold()] - {invoice.customer_id}:
                invoice.row.issues.append(
                    Issue(
                        "number_of_other_customer",
                        f"Another customer has an invoice {invoice.number} too. If it was moved "
                        "to this customer, the old one still counts until it's voided.",
                        Severity.WARNING,
                        "invoice_number",
                    )
                )

    def _plan_number(
        self,
        group: list[_NewInvoice],
        stored: list[Any],
        by_content: dict[str, list[Any]],
    ) -> None:
        """Decide about the rows of one customer that share an invoice number."""
        void_known = self.is_mapped("void_date")
        matched: set[int] = set()
        fresh: list[_NewInvoice] = []

        # Pair each row with a stored invoice of the same content: first where the void date
        # agrees too, then the rest. So of two equal invoices, the right one becomes void.
        def pair(invoice: _NewInvoice, *, same_reversal: bool) -> Any | None:
            for record in by_content.get(invoice.fingerprint, []):
                if record.id not in matched and (
                    not same_reversal or record.reversed_on == invoice.reversed_on
                ):
                    matched.add(record.id)
                    return record
            return None

        waiting = []
        for invoice in group:
            record = pair(invoice, same_reversal=void_known)
            if record is None:
                waiting.append(invoice)
                continue
            invoice.row.mark_existing("invoice", record.id)
            if self.is_mapped("memo") and record.memo != invoice.memo:
                invoice.row.issues.append(_not_updated("memo", record.memo, invoice.memo))
        for invoice in waiting:
            record = pair(invoice, same_reversal=False)
            if record is None:
                fresh.append(invoice)
            else:
                self._propose(record, invoice)

        # A stored invoice with this number that no row accounts for was probably edited in the
        # source system. Importing the new version as well would count it twice.
        unaccounted = [record for record in stored if record.id not in matched]
        valid = [record for record in unaccounted if record.reversed_on is None]
        for invoice in fresh:
            replaced = self._replaced_version(invoice, stored)
            candidates = valid or (unaccounted if invoice.reversed_on or not void_known else [])
            if replaced is not None and replaced.id in matched:
                self._block(
                    invoice,
                    replaced,
                    "It has the values from before a correction, and the file holds the corrected "
                    "version too. It isn't imported.",
                )
            elif replaced is not None and len(fresh) == 1:
                self._propose(replaced, invoice)
            elif candidates and (len(candidates) > 1 or len(fresh) > 1):
                self._block(
                    invoice,
                    candidates[0],
                    f"There are {len(candidates)} stored and {len(fresh)} new versions of this "
                    "number, so it isn't certain which one changed. Nothing is changed.",
                )
            elif candidates and candidates[0].reversed_on and not void_known:
                self._block(
                    invoice,
                    candidates[0],
                    "The stored invoice is voided, and the file has no void date column. So it "
                    "isn't clear if this is a new invoice with the same number.",
                )
            elif candidates:
                self._propose(candidates[0], invoice)
            else:
                self._accept(invoice, group, reused=bool(unaccounted))

    def _replaced_version(self, invoice: _NewInvoice, stored: list[Any]) -> Any | None:
        """The stored invoice that had exactly these values before it was corrected."""
        for record in stored:
            for correction in self._history.get(record.id, []):
                if correction.before["fingerprint"] == invoice.fingerprint:
                    return record
        return None

    def _accept(self, invoice: _NewInvoice, group: list[_NewInvoice], *, reused: bool) -> None:
        if reused:
            invoice.row.issues.append(
                Issue(
                    "number_of_voided_invoice",
                    f"Invoice {invoice.number} is voided here. This one is imported as a new "
                    "invoice with the same number.",
                    Severity.WARNING,
                    "invoice_number",
                )
            )
        others = [str(other.row.number) for other in group if other is not invoice]
        if others:
            invoice.row.issues.append(
                Issue(
                    "repeated_invoice_number",
                    f"Invoice number {invoice.number} is also on row {', '.join(others)}. "
                    "Each is imported and flagged for review.",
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
        reversed_on = _read_reversal(reader, "void_date", issued_on, "invoice")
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
            amount_minor=amount,
            currency=currency,
            memo=memo,
            reversed_on=reversed_on,
            fingerprint=_fingerprint(customer.id, number, issued_on, due_on, amount, currency),
        )

    @staticmethod
    def _compare(stored: Any, new: _NewInvoice) -> list[Change]:
        return _changes(
            [
                ("Number", stored.number, new.number),
                ("Invoice date", stored.issued_on, new.issued_on),
                ("Due date", stored.due_on, new.due_on),
                (
                    "Amount",
                    display(stored.amount_minor, stored.currency),
                    display(new.amount_minor, new.currency),
                ),
                ("Void date", stored.reversed_on, new.reversed_on),
            ]
        )

    def _block(self, invoice: _NewInvoice, stored: Any, why: str) -> None:
        changes = self._compare(stored, invoice)
        invoice.row.refuse(_conflict(f"Invoice {invoice.number}", changes, why), RowStatus.CONFLICT)
        invoice.row.point_at("invoice", stored.id)

    def _propose(self, stored: Any, invoice: _NewInvoice) -> None:
        new = invoice
        if not self.is_mapped("void_date"):
            new = replace(new, reversed_on=stored.reversed_on)
        if not self.is_mapped("memo"):
            new = replace(new, memo=stored.memo)
        if stored.currency != new.currency:
            why = "A change of currency can't be accepted as a correction. Nothing is changed."
            return self._block(new, stored, why)
        if stored.due_on and not new.due_on and not self.is_mapped("due_date"):
            why = "The file has no due date column, so nothing is changed. Choose that column."
            return self._block(new, stored, why)
        if new.reversed_on and new.reversed_on < new.issued_on:
            why = "The new invoice date is after the stored void date. Nothing is changed."
            return self._block(new, stored, why)

        changes = self._compare(stored, new)
        fields = (
            "number", "issued_on", "due_on", "amount_minor", "memo", "reversed_on", "fingerprint",
        )  # fmt: skip
        proposal = Proposal(
            entity_type="invoice",
            entity_id=stored.id,
            label=f"invoice {stored.number}",
            customer_id=stored.customer_id,
            from_version=stored.version,
            before=invoice_snapshot(stored),
            after=invoice_snapshot(new),
            values={name: getattr(new, name) for name in fields},
            changes=changes,
            rows=[invoice.row],
            affects_from=self._affects_from(stored, new),
        )
        _add_cautions(
            self.session,
            proposal,
            self._history.get(stored.id, []),
            self.batch_id,
            [stored.source_record_id],
        )
        self.proposals[proposal.key] = proposal
        invoice.row.refuse(_conflict(f"Invoice {new.number}", changes), RowStatus.CONFLICT)
        invoice.row.point_at("invoice", stored.id)

    @staticmethod
    def _affects_from(stored: Any, new: _NewInvoice) -> date | None:
        if stored.amount_minor != new.amount_minor or stored.issued_on != new.issued_on:
            return min(stored.issued_on, new.issued_on)
        days: list[date] = []
        if stored.due_on != new.due_on:
            # Without a due date it was never aged, so aging changes from the first day.
            days.append(min(stored.due_on or stored.issued_on, new.due_on or new.issued_on))
        if stored.reversed_on != new.reversed_on:
            days += [day for day in (stored.reversed_on, new.reversed_on) if day]
        return min(days, default=None)

    def apply(self, sources: dict[int, SourceRecord]) -> dict[str, Any]:
        created = []
        for new in self._new:
            invoice = Invoice(
                customer_id=new.customer_id,
                number=new.number,
                number_key=number_key(new.number),
                issued_on=new.issued_on,
                due_on=new.due_on,
                amount_minor=new.amount_minor,
                currency=new.currency,
                memo=new.memo,
                reversed_on=new.reversed_on,
                fingerprint=new.fingerprint,
                occurrence=self._claim_occurrence(new.fingerprint),
                source_record_id=sources[new.row.number].id,
            )
            self.session.add(invoice)
            created.append((new.row, invoice))
        self.session.flush()
        for row, invoice in created:
            row.point_at("invoice", invoice.id)
        linked = link_pending_allocations(self.session)
        self.session.flush()
        return {
            "invoices_created": len(created),
            "allocations_linked": [allocation.id for allocation in linked],
        }

    def _claim_occurrence(self, fingerprint: str) -> int:
        """The next free number among invoices with equal content."""
        occurrence = self._next_occurrence[fingerprint]
        self._next_occurrence[fingerprint] += 1
        return occurrence

    def correct(
        self,
        proposals: Iterable[Proposal],
        sources: dict[int, SourceRecord],
        *,
        actor_id: int,
        reason: str,
    ) -> tuple[list[RecordCorrection], list[int]]:
        chosen = list(proposals)
        for proposal in chosen:
            if proposal.before["fingerprint"] != proposal.after["fingerprint"]:
                proposal.values["occurrence"] = self._claim_occurrence(
                    proposal.after["fingerprint"]
                )
        return super().correct(chosen, sources, actor_id=actor_id, reason=reason)


def _not_updated(what: str, stored: str | None, new: str | None) -> Issue:
    return Issue(
        "detail_not_updated",
        f"The {what} is {stored or 'blank'} here and {new or 'blank'} in the file. It affects no "
        "balance, and the stored one is kept.",
        Severity.INFO,
        what,
    )


def _add_cautions(
    session: Session,
    proposal: Proposal,
    history: list[RecordCorrection],
    batch_id: int,
    source_ids: list[int],
) -> None:
    for caution in (
        superseded_caution(proposal.after, history),
        older_file_caution(session, batch_id, source_ids),
    ):
        if caution:
            proposal.cautions.append(caution)


# --- Payments and credits --------------------------------------------------------------------


@dataclass(slots=True)
class _SettlementRow:
    row: PlannedRow
    customer_id: int
    dated_on: date
    amount: int
    currency: str
    extras: dict[str, str | None]
    reversed_on: date | None
    line: Line | None

    @property
    def header(self) -> tuple[Any, ...]:
        """What every row of one payment or credit must repeat."""
        return (
            self.customer_id,
            self.dated_on,
            self.amount,
            self.currency,
            self.reversed_on,
            self.extras.get("reference"),
        )


@dataclass(frozen=True, slots=True)
class _Stored:
    record: Payment | Credit
    lines: list[Allocation]
    removed_lines: set[tuple[str, int, date]]  # Applied once, and not any more.


@dataclass(slots=True)
class _NewSettlement:
    external_id: str
    rows: list[_SettlementRow]
    existing_id: int | None
    new_lines: list[NewLine] = field(default_factory=list)


_UNRESOLVED_TEXT = {
    UnresolvedReason.INVOICE_NOT_FOUND: "no invoice with that number is imported yet",
    UnresolvedReason.OTHER_CUSTOMER: "that number belongs to another customer's invoice",
    UnresolvedReason.AMBIGUOUS: "this customer has several invoices with that number",
    UnresolvedReason.CURRENCY_MISMATCH: "the invoice is in another currency",
}


def _line_of(allocation: Allocation) -> Line:
    return Line(allocation.invoice_reference, allocation.amount_minor, allocation.applied_on)


def _lines_text(lines: list[Line], record: Payment | Credit) -> str:
    if not lines:
        return "nothing"
    return ", ".join(
        f"{line.reference} for {display(line.amount, record.currency)} on {line.applied_on}"
        for line in sorted(lines, key=lambda n: n.key)
    )


class SettlementPlanner(Planner):
    """Payments and credits: both arrive once and are applied to any number of invoices."""

    entity_type: str
    id_field: str
    date_field: str
    amount_field: str
    reversal_field: str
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

        self._customer_codes = {customer.id: code for code, customer in customers.items()}
        self._history = corrections_by_record(self.session, self.entity_type)
        stored = self._load_stored()
        similar = {external_id.casefold(): external_id for external_id in stored}
        for external_id, group in groups.items():
            known = stored.get(external_id)
            self._plan_group(external_id, group, known)
            if known is None and external_id.casefold() in similar:
                group[0][0].issues.append(
                    _similar_id_warning(
                        self.id_field,
                        f"{self.entity_type.capitalize()} IDs",
                        external_id,
                        similar[external_id.casefold()],
                    )
                )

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
        reversed_on = _read_reversal(reader, self.reversal_field, dated_on, self.entity_type)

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
            line = Line(reference, applied, applied_on or dated_on)
        return _SettlementRow(
            row, customer.id, dated_on, amount, currency, extras, reversed_on, line
        )

    def _plan_group(
        self,
        external_id: str,
        group: list[tuple[PlannedRow, _SettlementRow | None]],
        stored: _Stored | None,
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
                        f"The rows of {name} disagree on the customer, date, amount, currency, "
                        "reference or reversal. They must repeat the same values.",
                        field=self.id_field,
                    )
                )
            return

        first = parsed[0]
        plan = _NewSettlement(external_id, parsed, existing_id=None)
        stored_lines: Counter[tuple[str, int, date]] = Counter()
        if stored is not None:
            plan.existing_id = stored.record.id
            stored_lines = Counter(_line_of(a).key for a in stored.lines)
            if self._propose(name, parsed, stored, stored_lines):
                return

        for item in parsed:
            known = item.line is not None and stored_lines[item.line.key] > 0
            if known and item.line is not None:
                stored_lines[item.line.key] -= 1
            if plan.existing_id is not None and (known or item.line is None):
                item.row.mark_existing(self.entity_type, plan.existing_id)
                continue
            if item.line is None:
                continue
            new = self._resolve(item, item.line)
            plan.new_lines.append(new)
            if plan.existing_id is not None:
                item.row.issues.append(
                    Issue(
                        "adds_to_existing",
                        f"{name} is already imported. This adds the amount applied to "
                        f"{item.line.reference}.",
                        Severity.INFO,
                    )
                )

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

    def _resolve(self, item: _SettlementRow, line: Line) -> NewLine:
        """Tie a new line to its invoice, or warn that it can't be."""
        invoice_id, reason = self._index.resolve(item.customer_id, item.currency, line.reference)
        if reason is not None:
            item.row.issues.append(
                Issue(
                    reason.value,
                    f"Invoice {line.reference} can't be matched: {_UNRESOLVED_TEXT[reason]}. "
                    f"The {self.entity_type} is imported and this amount stays unapplied.",
                    Severity.WARNING,
                    "invoice_number",
                )
            )
        return NewLine(item.row.number, line, invoice_id, reason)

    def _propose(
        self,
        name: str,
        parsed: list[_SettlementRow],
        stored: _Stored,
        stored_lines: Counter[tuple[str, int, date]],
    ) -> bool:
        """Report how the file disagrees with the stored record. False when it doesn't."""
        record, first = stored.record, parsed[0]
        dated_on = record.received_on if isinstance(record, Payment) else record.issued_on
        reversed_on = (
            first.reversed_on if self.is_mapped(self.reversal_field) else record.reversed_on
        )
        details = {
            name: first.extras[name] if self.is_mapped(name) else getattr(record, name)
            for name in self.extra_fields
        }
        # Without the applied columns, the file doesn't say what this is applied to.
        has_lines = self.is_mapped("invoice_number")
        file_lines = Counter(item.line.key for item in parsed if item.line)
        missing = stored_lines - file_lines if has_lines else Counter()
        new = file_lines - stored_lines
        moved_customer = record.customer_id != first.customer_id

        header = [
            (
                "Customer",
                self._customer_codes[record.customer_id],
                self._customer_codes[first.customer_id],
            ),
            ("Date", dated_on, first.dated_on),
            (
                "Amount",
                display(record.amount_minor, record.currency),
                display(first.amount, first.currency),
            ),
            ("Reversal date", record.reversed_on, reversed_on),
        ]
        if isinstance(record, Payment):
            header.append(("Reference", record.reference, details["reference"]))
        changes = _changes(header)
        # Adding a line to what is stored is normal. Removing one isn't, and neither is adding
        # back a line that a correction removed.
        if missing or (new and (changes or any(key in stored.removed_lines for key in new))):
            before = [_line_of(allocation) for allocation in stored.lines]
            after = [item.line for item in parsed if item.line]
            changes += _changes(
                [("Applied to", _lines_text(before, record), _lines_text(after, record))]
            )
        if not changes:
            for field_name in self.extra_fields:
                old = getattr(record, field_name)
                if field_name != "reference" and details[field_name] != old:
                    first.row.issues.append(_not_updated(field_name, old, details[field_name]))
            return False

        blocked = None
        if record.currency != first.currency:
            blocked = "A change of currency can't be accepted as a correction. Nothing is changed."
        elif moved_customer and stored.lines and not has_lines:
            blocked = (
                "It is applied to invoices of the first customer, and the file doesn't say what it "
                "is applied to now. Nothing is changed."
            )
        elif reversed_on and reversed_on < first.dated_on:
            blocked = "The new date is after the stored reversal date. Nothing is changed."
        if blocked is None:
            self._add_proposal(
                name, parsed, stored, changes, missing, moved_customer, reversed_on, details
            )
        for item in parsed:
            item.row.refuse(_conflict(name, changes, blocked), RowStatus.CONFLICT)
            item.row.point_at(self.entity_type, record.id)
        return True

    def _add_proposal(
        self,
        name: str,
        parsed: list[_SettlementRow],
        stored: _Stored,
        changes: list[Change],
        missing: Counter[tuple[str, int, date]],
        moved_customer: bool,
        reversed_on: date | None,
        details: dict[str, str | None],
    ) -> None:
        record, first = stored.record, parsed[0]
        dated_on = record.received_on if isinstance(record, Payment) else record.issued_on
        # A line that stays keeps its row. When the customer changes, none can stay: each is
        # matched again, among the new customer's invoices.
        to_retire = Counter(missing)
        retired = []
        for allocation in stored.lines:
            key = _line_of(allocation).key
            if moved_customer or to_retire[key] > 0:
                to_retire[key] -= 1
                retired.append(allocation)
        kept = Counter(_line_of(a).key for a in stored.lines if a not in retired)
        kept_lines = [_line_of(a) for a in stored.lines if a not in retired]
        added = []
        for item in parsed:
            if item.line is None:
                continue
            if kept[item.line.key] > 0:
                kept[item.line.key] -= 1
            else:
                added.append(self._resolve(item, item.line))

        moves_balance = (
            moved_customer or dated_on != first.dated_on or record.amount_minor != first.amount
        )
        days = [min(dated_on, first.dated_on)] if moves_balance else []
        days += [max(a.applied_on, dated_on) for a in retired]
        days += [max(n.line.applied_on, first.dated_on) for n in added]
        if record.reversed_on != reversed_on:
            days += [day for day in (record.reversed_on, reversed_on) if day]

        proposal = Proposal(
            entity_type=self.entity_type,
            entity_id=record.id,
            label=f"{self.entity_type} {record.external_id}",
            customer_id=record.customer_id,
            from_version=record.version,
            before=settlement_snapshot(
                customer_id=record.customer_id,
                external_id=record.external_id,
                dated_on=dated_on,
                amount=record.amount_minor,
                currency=record.currency,
                reversed_on=record.reversed_on,
                details={field_name: getattr(record, field_name) for field_name in details},
                lines=[_line_of(allocation) for allocation in stored.lines],
            ),
            after=settlement_snapshot(
                customer_id=first.customer_id,
                external_id=record.external_id,
                dated_on=first.dated_on,
                amount=first.amount,
                currency=first.currency,
                reversed_on=reversed_on,
                details=details,
                lines=[*kept_lines, *(n.line for n in added)],
            ),
            values={
                "customer_id": first.customer_id,
                "received_on" if isinstance(record, Payment) else "issued_on": first.dated_on,
                "amount_minor": first.amount,
                "reversed_on": reversed_on,
                **details,
            },
            changes=changes,
            rows=[item.row for item in parsed],
            affects_from=min(days, default=None),
            retired=retired,
            added=added,
        )
        _add_cautions(
            self.session,
            proposal,
            self._history.get(record.id, []),
            self.batch_id,
            [record.source_record_id, *(a.source_record_id for a in stored.lines)],
        )
        if retired and not proposal.cautions and not self._reversal_explains(reversed_on, record):
            proposal.cautions.append(
                "The file no longer shows an application that was imported before. It may have "
                "been reversed, or the file may be from before it was made."
            )
        self.proposals[proposal.key] = proposal

    @staticmethod
    def _reversal_explains(reversed_on: date | None, record: Payment | Credit) -> bool:
        return reversed_on is not None and record.reversed_on is None

    def _load_stored(self) -> dict[str, _Stored]:
        owner = self._allocation_owner()
        lines: dict[int, list[Allocation]] = defaultdict(list)
        removed: dict[int, set[tuple[str, int, date]]] = defaultdict(set)
        for allocation in self.session.scalars(
            select(Allocation).where(owner.is_not(None)).order_by(Allocation.id)
        ):
            owner_id = getattr(allocation, owner.key)
            if allocation.retired_by_id is None:
                lines[owner_id].append(allocation)
            else:
                removed[owner_id].add(_line_of(allocation).key)
        return {
            record.external_id: _Stored(record, lines[record.id], removed[record.id])
            for record in self._stored_records()
        }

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
            for new in plan.new_lines:
                self.session.add(
                    Allocation(
                        **{self._allocation_owner().key: owner_id},
                        invoice_id=new.invoice_id,
                        invoice_reference=new.line.reference,
                        unresolved_reason=new.unresolved_reason,
                        amount_minor=new.line.amount,
                        applied_on=new.line.applied_on,
                        source_record_id=sources[new.row_number].id,
                    )
                )
                allocation_count += 1
            for item in plan.rows:
                if item.row.status is RowStatus.ACCEPTED:
                    item.row.point_at(self.entity_type, owner_id)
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
    reversal_field = "reversal_date"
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
            reversed_on=first.reversed_on,
            source_record_id=source_record_id,
        )


class CreditPlanner(SettlementPlanner):
    record_type = RecordType.CREDITS
    entity_type = "credit"
    id_field = "credit_id"
    date_field = "credit_date"
    amount_field = "credit_amount"
    reversal_field = "void_date"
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
            reversed_on=first.reversed_on,
            source_record_id=source_record_id,
        )


PLANNERS: dict[RecordType, type[Planner]] = {
    planner.record_type: planner
    for planner in (CustomerPlanner, InvoicePlanner, PaymentPlanner, CreditPlanner)
}
