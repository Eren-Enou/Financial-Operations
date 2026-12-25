"""Reads accounting records into the facts that the calculations work on."""

from datetime import date

from sqlalchemy import select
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


def load_ledger(session: Session, as_of: date) -> Ledger:
    """The organization's ledger. The session's scope limits what is read."""
    invoices = [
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
            )
        )
    ]
    settlements = [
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
            )
        )
    ]
    settlements += [
        SettlementFact(SettlementKind.CREDIT, *row)
        for row in session.execute(
            select(
                Credit.id,
                Credit.customer_id,
                Credit.external_id,
                Credit.issued_on,
                Credit.amount_minor,
                Credit.currency,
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
        )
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
    return build_ledger(as_of, invoices, settlements, allocations)
