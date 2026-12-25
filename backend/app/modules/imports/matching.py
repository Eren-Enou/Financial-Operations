"""Ties the invoice number on a payment or credit to an invoice, or says why it can't."""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.imports.types import UnresolvedReason
from app.modules.records.models import Allocation, Credit, Invoice, Payment


def number_key(number: str) -> str:
    """Letters and digits only, so "INV-1042", "inv 1042" and "INV1042" compare equal."""
    return re.sub(r"[^A-Z0-9]", "", number.upper()) or number.upper()


@dataclass(slots=True)
class InvoiceIndex:
    _by_customer: dict[tuple[int, str], list[tuple[int, str, bool]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    _numbers: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, session: Session) -> "InvoiceIndex":
        index = cls()
        for row in session.execute(
            select(
                Invoice.id,
                Invoice.customer_id,
                Invoice.number,
                Invoice.currency,
                Invoice.reversed_on,
            )
        ):
            key = row.number.casefold()
            index._by_customer[(row.customer_id, key)].append(
                (row.id, row.currency, row.reversed_on is not None)
            )
            index._numbers.add(key)
        return index

    def resolve(
        self, customer_id: int, currency: str, reference: str
    ) -> tuple[int | None, UnresolvedReason | None]:
        """Match only what is certain: one invoice, same customer, same number, same currency.

        A voided invoice gives way to a valid one with its number, and counts only when it's
        the only one.
        """
        key = reference.casefold()
        everything = self._by_customer.get((customer_id, key), [])
        candidates = [c for c in everything if not c[2]] or everything
        if len(candidates) > 1:
            return None, UnresolvedReason.AMBIGUOUS
        if not candidates:
            if key in self._numbers:
                return None, UnresolvedReason.OTHER_CUSTOMER
            return None, UnresolvedReason.INVOICE_NOT_FOUND
        invoice_id, invoice_currency, _ = candidates[0]
        if invoice_currency != currency:
            return None, UnresolvedReason.CURRENCY_MISMATCH
        return invoice_id, None


def link_pending_allocations(session: Session) -> list[Allocation]:
    """Retry references that had no match, after invoices arrive or are corrected.

    Payments are often imported before their invoices. The source named the invoice all along,
    so this completes a reference and changes no imported value. Returns what was linked.
    """
    pending = session.scalars(
        select(Allocation).where(
            Allocation.invoice_id.is_(None), Allocation.retired_by_id.is_(None)
        )
    ).all()
    if not pending:
        return []
    owners: dict[tuple[str, int], tuple[int, str]] = {}
    for kind, model in (("payment", Payment), ("credit", Credit)):
        for row in session.execute(select(model.id, model.customer_id, model.currency)):
            owners[(kind, row.id)] = (row.customer_id, row.currency)
    index = InvoiceIndex.load(session)
    linked = []
    for allocation in pending:
        if allocation.payment_id is not None:
            owner = owners[("payment", allocation.payment_id)]
        else:
            assert allocation.credit_id is not None
            owner = owners[("credit", allocation.credit_id)]
        invoice_id, reason = index.resolve(*owner, allocation.invoice_reference)
        if invoice_id is not None:
            linked.append(allocation)
        if (invoice_id, reason) != (allocation.invoice_id, allocation.unresolved_reason):
            allocation.invoice_id, allocation.unresolved_reason = invoice_id, reason
    return linked
