"""Reads the current version of the accounting records into plain facts for the calculations."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app.modules.receivables.ledger import (
    AllocationFact,
    InvoiceFact,
    Ledger,
    SettlementFact,
    SettlementKind,
    build_ledger,
)
from app.modules.records.models import Allocation, Credit, Invoice, Payment


@dataclass(frozen=True, slots=True)
class Facts:
    """Everything that balances are calculated from, for any reporting date."""

    invoices: tuple[InvoiceFact, ...]
    settlements: tuple[SettlementFact, ...]
    allocations: tuple[AllocationFact, ...]

    def ledger(self, as_of: date) -> Ledger:
        return build_ledger(as_of, self.invoices, self.settlements, self.allocations)

    def of_customers(self, ids: set[int]) -> "Facts":
        settlements = tuple(s for s in self.settlements if s.customer_id in ids)
        kept = {(s.kind, s.id) for s in settlements}
        return Facts(
            tuple(i for i in self.invoices if i.customer_id in ids),
            settlements,
            tuple(a for a in self.allocations if (a.kind, a.settlement_id) in kept),
        )


def load_facts(session: Session, *, with_retired_after: int | None = None) -> Facts:
    """The organization's facts. The session's scope limits what is read.

    `with_retired_after` adds the applications that a correction after that one replaced.
    """
    valid: ColumnElement[bool] = Allocation.retired_by_id.is_(None)
    if with_retired_after is not None:
        valid = or_(valid, Allocation.retired_by_id > with_retired_after)
    invoices = tuple(
        InvoiceFact(*row)
        for row in session.execute(
            select(
                Invoice.id,
                Invoice.customer_id,
                Invoice.number,
                Invoice.number_key,
                Invoice.issued_on,
                Invoice.due_on,
                Invoice.amount_minor,
                Invoice.currency,
                Invoice.reversed_on,
            )
        )
    )
    payments = [
        SettlementFact(SettlementKind.PAYMENT, *row)
        for row in session.execute(
            select(
                Payment.id,
                Payment.customer_id,
                Payment.external_id,
                Payment.received_on,
                Payment.amount_minor,
                Payment.currency,
                Payment.reference,
                Payment.reversed_on,
            )
        )
    ]
    credits = [
        SettlementFact(SettlementKind.CREDIT, *row[:-1], reversed_on=row.reversed_on)
        for row in session.execute(
            select(
                Credit.id,
                Credit.customer_id,
                Credit.external_id,
                Credit.issued_on,
                Credit.amount_minor,
                Credit.currency,
                Credit.reversed_on,
            )
        )
    ]
    allocations = []
    for row in session.execute(
        select(
            Allocation.id,
            Allocation.payment_id,
            Allocation.credit_id,
            Allocation.invoice_id,
            Allocation.invoice_reference,
            Allocation.unresolved_reason,
            Allocation.amount_minor,
            Allocation.applied_on,
        ).where(valid)
    ):
        is_payment = row.payment_id is not None
        allocations.append(
            AllocationFact(
                id=row.id,
                kind=SettlementKind.PAYMENT if is_payment else SettlementKind.CREDIT,
                settlement_id=row.payment_id if is_payment else row.credit_id,
                invoice_id=row.invoice_id,
                invoice_reference=row.invoice_reference,
                unresolved_reason=row.unresolved_reason,
                amount=row.amount_minor,
                applied_on=row.applied_on,
            )
        )
    return Facts(invoices, (*payments, *credits), tuple(allocations))


def load_ledger(session: Session, as_of: date) -> Ledger:
    return load_facts(session).ledger(as_of)
