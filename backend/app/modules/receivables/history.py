"""The records as they were at an earlier point, rebuilt from what is stored.

Records are never deleted, a correction keeps the values from before it, and a replaced
application is retired instead of removed. So a small note of how far the records had come is
enough to rebuild them: the newest IDs, and which references had no match yet.
"""

from dataclasses import replace
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.receivables.ledger import InvoiceFact, SettlementFact, SettlementKind
from app.modules.receivables.loading import Facts, load_facts
from app.modules.records.models import Allocation, Credit, Invoice, Payment, RecordCorrection
from app.money import parse_amount

RecordState = dict[str, Any]


def record_state(session: Session) -> RecordState:
    def newest(column: Any) -> int:
        return session.scalar(select(func.max(column))) or 0

    pending = session.execute(
        select(Allocation.id, Allocation.unresolved_reason).where(
            Allocation.invoice_id.is_(None), Allocation.retired_by_id.is_(None)
        )
    )
    return {
        "invoice": newest(Invoice.id),
        "payment": newest(Payment.id),
        "credit": newest(Credit.id),
        "allocation": newest(Allocation.id),
        "correction": newest(RecordCorrection.id),
        "unmatched": {str(row.id): row.unresolved_reason for row in pending},
    }


def facts_at(session: Session, state: RecordState) -> Facts:
    """The facts as they were when `state` was noted."""
    now = load_facts(session, with_retired_after=state["correction"])
    undone: dict[tuple[str, int], dict[str, Any]] = {}
    for row in session.execute(
        select(RecordCorrection.entity_type, RecordCorrection.entity_id, RecordCorrection.before)
        .where(RecordCorrection.id > state["correction"])
        .order_by(RecordCorrection.id)
    ):
        # The first correction since then holds the values of that time.
        undone.setdefault((row.entity_type, row.entity_id), row.before)

    def invoice(fact: InvoiceFact) -> InvoiceFact:
        old = undone.get(("invoice", fact.id))
        if old is None:
            return fact
        return replace(
            fact,
            customer_id=old["customer_id"],
            number=old["number"],
            issued_on=date.fromisoformat(old["issued_on"]),
            due_on=_date(old["due_on"]),
            amount=parse_amount(old["amount"], old["currency"]),
            currency=old["currency"],
            reversed_on=_date(old["reversed_on"]),
        )

    def settlement(fact: SettlementFact) -> SettlementFact:
        old = undone.get((str(fact.kind), fact.id))
        if old is None:
            return fact
        return replace(
            fact,
            customer_id=old["customer_id"],
            dated_on=date.fromisoformat(old["dated_on"]),
            amount=parse_amount(old["amount"], old["currency"]),
            currency=old["currency"],
            reference=old["reference"] if fact.kind is SettlementKind.PAYMENT else fact.reference,
            reversed_on=_date(old["reversed_on"]),
        )

    unmatched = state["unmatched"]
    return Facts(
        tuple(invoice(i) for i in now.invoices if i.id <= state["invoice"]),
        tuple(settlement(s) for s in now.settlements if s.id <= state[str(s.kind)]),
        tuple(
            replace(a, invoice_id=None, unresolved_reason=unmatched[str(a.id)])
            if str(a.id) in unmatched
            else a
            for a in now.allocations
            if a.id <= state["allocation"]
        ),
    )


def _date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None
