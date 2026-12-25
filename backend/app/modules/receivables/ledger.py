"""Receivables calculations for one reporting date.

This module is pure: facts in, figures out, no database and no clock. docs/FINANCIAL_RULES.md
describes the same rules in words. All amounts are integer minor units of the record's own
currency, and amounts in different currencies are never added together.

What counts on reporting date D:

* An invoice counts if it was issued on or before D.
* A payment or credit counts if it is dated on or before D.
* An allocation counts from its effective date: the latest of its own date, its payment's or
  credit's date, and its invoice's date. Money received before the invoice existed is
  unapplied until the invoice is issued.
* An allocation without a matched invoice never lowers an invoice. Its amount is unapplied.
* A record that was voided or reversed on day R counts until the day before R. So a void dated
  like the record itself means that it never counted. An amount applied to a voided invoice is
  unapplied again from that day.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from functools import cached_property


class Bucket(StrEnum):
    CURRENT = "current"  # Due on the reporting date or later.
    DAYS_1_30 = "days_1_30"
    DAYS_31_60 = "days_31_60"
    DAYS_61_90 = "days_61_90"
    DAYS_OVER_90 = "days_over_90"
    NO_DUE_DATE = "no_due_date"  # Can't be aged. Never assumed to be current.


OVERDUE_BUCKETS = (Bucket.DAYS_1_30, Bucket.DAYS_31_60, Bucket.DAYS_61_90, Bucket.DAYS_OVER_90)


class InvoiceStatus(StrEnum):
    UNPAID = "unpaid"
    PARTIALLY_PAID = "partially_paid"
    PAID = "paid"
    OVER_APPLIED = "over_applied"


class SettlementKind(StrEnum):
    PAYMENT = "payment"
    CREDIT = "credit"


@dataclass(frozen=True, slots=True)
class InvoiceFact:
    id: int
    customer_id: int
    number: str
    number_key: str
    issued_on: date
    due_on: date | None
    amount: int
    currency: str
    reversed_on: date | None = None


@dataclass(frozen=True, slots=True)
class SettlementFact:
    """A payment or a credit memo."""

    kind: SettlementKind
    id: int
    customer_id: int
    external_id: str
    dated_on: date
    amount: int
    currency: str
    reference: str | None = None
    reversed_on: date | None = None


@dataclass(frozen=True, slots=True)
class AllocationFact:
    id: int
    kind: SettlementKind
    settlement_id: int
    invoice_id: int | None
    invoice_reference: str
    unresolved_reason: str | None
    amount: int
    applied_on: date


def bucket_for(due_on: date | None, as_of: date) -> Bucket:
    if due_on is None:
        return Bucket.NO_DUE_DATE
    days = (as_of - due_on).days
    if days <= 0:
        return Bucket.CURRENT
    if days <= 30:
        return Bucket.DAYS_1_30
    if days <= 60:
        return Bucket.DAYS_31_60
    if days <= 90:
        return Bucket.DAYS_61_90
    return Bucket.DAYS_OVER_90


@dataclass(frozen=True, slots=True)
class AppliedLine:
    """An allocation seen from the reporting date: when it takes effect, and if it counts yet."""

    allocation: AllocationFact
    settlement: SettlementFact
    effective_on: date | None  # Null when the invoice reference isn't matched.
    ended_on: date | None  # When its invoice, payment or credit was voided or reversed.
    counted: bool


@dataclass(frozen=True, slots=True)
class InvoicePosition:
    invoice: InvoiceFact
    paid: int
    credited: int
    bucket: Bucket
    days_past_due: int | None  # Null without a due date. Zero or less means not due yet.
    lines: tuple[AppliedLine, ...]

    @property
    def applied(self) -> int:
        return self.paid + self.credited

    @property
    def outstanding(self) -> int:
        return max(self.invoice.amount - self.applied, 0)

    @property
    def over_applied(self) -> int:
        """More was applied than was invoiced. Kept apart so it can't hide other balances."""
        return max(self.applied - self.invoice.amount, 0)

    @property
    def is_overdue(self) -> bool:
        return self.outstanding > 0 and self.bucket in OVERDUE_BUCKETS

    @property
    def status(self) -> InvoiceStatus:
        if self.applied > self.invoice.amount:
            return InvoiceStatus.OVER_APPLIED
        if self.applied == self.invoice.amount:
            return InvoiceStatus.PAID
        return InvoiceStatus.PARTIALLY_PAID if self.applied else InvoiceStatus.UNPAID


@dataclass(frozen=True, slots=True)
class SettlementPosition:
    settlement: SettlementFact
    applied: int
    lines: tuple[AppliedLine, ...]

    @property
    def unapplied(self) -> int:
        return max(self.settlement.amount - self.applied, 0)

    @property
    def over_allocated(self) -> int:
        return max(self.applied - self.settlement.amount, 0)


@dataclass(slots=True)
class Totals:
    """Sums for one currency.

    Two routes lead to the net receivable, and `difference` compares them: from the source
    documents (invoiced - paid - credited), and from the open positions. It is always zero
    unless the calculation itself is wrong.
    """

    currency: str
    invoiced: int = 0
    payments: int = 0
    credits: int = 0
    outstanding: int = 0
    overdue: int = 0
    over_applied: int = 0
    unapplied_payments: int = 0
    unapplied_credits: int = 0
    over_allocated: int = 0
    open_invoices: int = 0
    overdue_invoices: int = 0
    buckets: dict[Bucket, int] = field(default_factory=lambda: dict.fromkeys(Bucket, 0))
    bucket_counts: dict[Bucket, int] = field(default_factory=lambda: dict.fromkeys(Bucket, 0))
    oldest_due_on: date | None = None

    @property
    def net(self) -> int:
        return self.invoiced - self.payments - self.credits

    @property
    def net_from_positions(self) -> int:
        return (
            self.outstanding
            - self.over_applied
            - self.unapplied_payments
            - self.unapplied_credits
            + self.over_allocated
        )

    @property
    def difference(self) -> int:
        return self.net - self.net_from_positions


def summarize(
    invoices: Iterable[InvoicePosition], settlements: Iterable[SettlementPosition]
) -> dict[str, Totals]:
    """Total up positions per currency. Any set of positions works: one customer's, or all."""
    totals: dict[str, Totals] = {}

    def of(currency: str) -> Totals:
        return totals.setdefault(currency, Totals(currency))

    for position in invoices:
        total = of(position.invoice.currency)
        total.invoiced += position.invoice.amount
        total.over_applied += position.over_applied
        if position.outstanding > 0:
            total.outstanding += position.outstanding
            total.open_invoices += 1
            total.buckets[position.bucket] += position.outstanding
            total.bucket_counts[position.bucket] += 1
            due_on = position.invoice.due_on
            if due_on and (total.oldest_due_on is None or due_on < total.oldest_due_on):
                total.oldest_due_on = due_on
        if position.is_overdue:
            total.overdue += position.outstanding
            total.overdue_invoices += 1
    for settled in settlements:
        total = of(settled.settlement.currency)
        total.over_allocated += settled.over_allocated
        if settled.settlement.kind is SettlementKind.PAYMENT:
            total.payments += settled.settlement.amount
            total.unapplied_payments += settled.unapplied
        else:
            total.credits += settled.settlement.amount
            total.unapplied_credits += settled.unapplied
    return dict(sorted(totals.items()))


@dataclass(frozen=True)
class Ledger:
    """Every position as of the reporting date."""

    as_of: date
    invoices: tuple[InvoicePosition, ...]
    settlements: tuple[SettlementPosition, ...]

    @cached_property
    def totals(self) -> dict[str, Totals]:
        return summarize(self.invoices, self.settlements)

    @cached_property
    def by_customer(self) -> dict[int, dict[str, Totals]]:
        invoices: dict[int, list[InvoicePosition]] = defaultdict(list)
        settlements: dict[int, list[SettlementPosition]] = defaultdict(list)
        for position in self.invoices:
            invoices[position.invoice.customer_id].append(position)
        for settled in self.settlements:
            settlements[settled.settlement.customer_id].append(settled)
        return {
            customer_id: summarize(invoices[customer_id], settlements[customer_id])
            for customer_id in sorted(invoices.keys() | settlements.keys())
        }


def _counts(starts_on: date, reversed_on: date | None, as_of: date) -> bool:
    return starts_on <= as_of and (reversed_on is None or as_of < reversed_on)


def build_ledger(
    as_of: date,
    invoices: Iterable[InvoiceFact],
    settlements: Iterable[SettlementFact],
    allocations: Iterable[AllocationFact],
) -> Ledger:
    all_invoices = {invoice.id: invoice for invoice in invoices}
    all_settlements = {(s.kind, s.id): s for s in settlements}

    by_invoice: dict[int, list[AppliedLine]] = defaultdict(list)
    by_settlement: dict[tuple[SettlementKind, int], list[AppliedLine]] = defaultdict(list)
    for allocation in allocations:
        key = (allocation.kind, allocation.settlement_id)
        settlement = all_settlements[key]
        effective_on = None
        ends = [settlement.reversed_on]
        if allocation.invoice_id is not None:
            invoice = all_invoices[allocation.invoice_id]
            effective_on = max(allocation.applied_on, settlement.dated_on, invoice.issued_on)
            ends.append(invoice.reversed_on)
        ended_on = min((day for day in ends if day is not None), default=None)
        counted = effective_on is not None and _counts(effective_on, ended_on, as_of)
        line = AppliedLine(allocation, settlement, effective_on, ended_on, counted)
        by_settlement[key].append(line)
        if allocation.invoice_id is not None:
            by_invoice[allocation.invoice_id].append(line)

    def in_order(lines: list[AppliedLine]) -> tuple[AppliedLine, ...]:
        return tuple(sorted(lines, key=lambda n: (n.effective_on or date.max, n.allocation.id)))

    invoice_positions = []
    for invoice in sorted(all_invoices.values(), key=lambda i: (i.issued_on, i.id)):
        if not _counts(invoice.issued_on, invoice.reversed_on, as_of):
            continue
        lines = in_order(by_invoice[invoice.id])
        paid = credited = 0
        for line in lines:
            if line.counted and line.settlement.kind is SettlementKind.PAYMENT:
                paid += line.allocation.amount
            elif line.counted:
                credited += line.allocation.amount
        invoice_positions.append(
            InvoicePosition(
                invoice=invoice,
                paid=paid,
                credited=credited,
                bucket=bucket_for(invoice.due_on, as_of),
                days_past_due=(as_of - invoice.due_on).days if invoice.due_on else None,
                lines=lines,
            )
        )

    settlement_positions = []
    for key, settlement in sorted(
        all_settlements.items(), key=lambda item: (item[1].dated_on, item[0])
    ):
        if not _counts(settlement.dated_on, settlement.reversed_on, as_of):
            continue
        lines = in_order(by_settlement[key])
        applied = sum(line.allocation.amount for line in lines if line.counted)
        settlement_positions.append(SettlementPosition(settlement, applied, lines))

    return Ledger(as_of, tuple(invoice_positions), tuple(settlement_positions))
