from collections.abc import Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.modules.exceptions.models import ExceptionLink
from app.modules.identity.context import Context, ContextDep
from app.modules.imports.types import UnresolvedReason
from app.modules.receivables.ledger import (
    AppliedLine,
    Bucket,
    InvoicePosition,
    InvoiceStatus,
    Ledger,
    SettlementKind,
    SettlementPosition,
    Totals,
)
from app.modules.receivables.loading import load_ledger
from app.modules.records.models import Credit, Customer, Invoice, Payment
from app.modules.records.service import customer_names, require
from app.money import to_text

router = APIRouter(tags=["Receivables"])

AsOf = Annotated[date | None, Query(description="Reporting date. Today when left out.")]
Amount = Annotated[str, Field(description="Exact decimal text in the stated currency.")]


class BucketOut(BaseModel):
    bucket: Bucket
    amount: Amount
    invoices: int


class TotalsOut(BaseModel):
    currency: str
    invoiced: Amount
    payments: Amount
    credits: Amount
    net: Amount
    outstanding: Amount
    overdue: Amount
    over_applied: Amount
    unapplied_payments: Amount
    unapplied_credits: Amount
    over_allocated: Amount
    difference: Amount
    open_invoices: int
    overdue_invoices: int
    oldest_due_on: date | None
    buckets: list[BucketOut]


class SummaryOut(BaseModel):
    as_of: date
    currencies: list[TotalsOut]


class CustomerBalanceOut(BaseModel):
    customer_id: int
    code: str
    name: str
    # Null when the customer has no records on the reporting date. That isn't a zero balance.
    totals: TotalsOut | None


class CustomerBalancesOut(BaseModel):
    as_of: date
    rows: list[CustomerBalanceOut]


class InvoiceRowOut(BaseModel):
    id: int
    number: str
    customer_id: int
    customer_name: str
    issued_on: date
    due_on: date | None
    currency: str
    amount: Amount
    paid: Amount
    credited: Amount
    outstanding: Amount
    over_applied: Amount
    status: InvoiceStatus
    bucket: Bucket
    days_past_due: int | None


class CurrencySumOut(BaseModel):
    currency: str
    amount: Amount
    open_amount: Amount


class InvoicesOut(BaseModel):
    as_of: date
    total: int
    sums: list[CurrencySumOut]  # Over every matching invoice, not only this page.
    rows: list[InvoiceRowOut]


class SettlementRowOut(BaseModel):
    kind: SettlementKind
    id: int
    external_id: str
    customer_id: int
    customer_name: str
    dated_on: date
    reference: str | None
    currency: str
    amount: Amount
    applied: Amount
    unapplied: Amount
    over_allocated: Amount


class SettlementsOut(BaseModel):
    as_of: date
    total: int
    sums: list[CurrencySumOut]
    rows: list[SettlementRowOut]


class AppliedLineOut(BaseModel):
    """One allocation, and whether it counts on the reporting date."""

    allocation_id: int
    kind: SettlementKind
    settlement_id: int
    settlement_label: str
    invoice_id: int | None
    invoice_reference: str
    unresolved_reason: UnresolvedReason | None
    amount: Amount
    applied_on: date
    effective_on: date | None
    ended_on: date | None  # When its invoice, payment or credit was voided or reversed.
    counted: bool


class CustomerOut(BaseModel):
    id: int
    code: str
    name: str
    email: str | None
    phone: str | None
    payment_terms_days: int | None
    source_record_id: int


class CustomerDetailOut(BaseModel):
    as_of: date
    customer: CustomerOut
    totals: list[TotalsOut]
    invoices: list[InvoiceRowOut]
    settlements: list[SettlementRowOut]


class InvoiceDetailOut(BaseModel):
    as_of: date
    # Null when the invoice was issued after the reporting date.
    position: InvoiceRowOut | None
    number: str
    customer_id: int
    customer_name: str
    issued_on: date
    due_on: date | None
    memo: str | None
    source_record_id: int
    version: int  # Above 1 when corrections were accepted.
    reversed_on: date | None
    lines: list[AppliedLineOut]
    exception_ids: list[int]


class SettlementDetailOut(BaseModel):
    as_of: date
    position: SettlementRowOut | None
    kind: SettlementKind
    external_id: str
    customer_id: int
    customer_name: str
    dated_on: date
    method: str | None
    note: str | None
    source_record_id: int
    version: int  # Above 1 when corrections were accepted.
    reversed_on: date | None
    lines: list[AppliedLineOut]
    exception_ids: list[int]


def totals_out(totals: Totals) -> TotalsOut:
    def text(minor: int) -> str:
        return to_text(minor, totals.currency)

    return TotalsOut(
        currency=totals.currency,
        invoiced=text(totals.invoiced),
        payments=text(totals.payments),
        credits=text(totals.credits),
        net=text(totals.net),
        outstanding=text(totals.outstanding),
        overdue=text(totals.overdue),
        over_applied=text(totals.over_applied),
        unapplied_payments=text(totals.unapplied_payments),
        unapplied_credits=text(totals.unapplied_credits),
        over_allocated=text(totals.over_allocated),
        difference=text(totals.difference),
        open_invoices=totals.open_invoices,
        overdue_invoices=totals.overdue_invoices,
        oldest_due_on=totals.oldest_due_on,
        buckets=[
            BucketOut(
                bucket=bucket,
                amount=text(totals.buckets[bucket]),
                invoices=totals.bucket_counts[bucket],
            )
            for bucket in Bucket
        ],
    )


def _invoice_row(position: InvoicePosition, names: dict[int, str]) -> InvoiceRowOut:
    invoice = position.invoice

    def text(minor: int) -> str:
        return to_text(minor, invoice.currency)

    return InvoiceRowOut(
        id=invoice.id,
        number=invoice.number,
        customer_id=invoice.customer_id,
        customer_name=names[invoice.customer_id],
        issued_on=invoice.issued_on,
        due_on=invoice.due_on,
        currency=invoice.currency,
        amount=text(invoice.amount),
        paid=text(position.paid),
        credited=text(position.credited),
        outstanding=text(position.outstanding),
        over_applied=text(position.over_applied),
        status=position.status,
        bucket=position.bucket,
        days_past_due=position.days_past_due,
    )


def _settlement_row(position: SettlementPosition, names: dict[int, str]) -> SettlementRowOut:
    item = position.settlement

    def text(minor: int) -> str:
        return to_text(minor, item.currency)

    return SettlementRowOut(
        kind=item.kind,
        id=item.id,
        external_id=item.external_id,
        customer_id=item.customer_id,
        customer_name=names[item.customer_id],
        dated_on=item.dated_on,
        reference=item.reference,
        currency=item.currency,
        amount=text(item.amount),
        applied=text(position.applied),
        unapplied=text(position.unapplied),
        over_allocated=text(position.over_allocated),
    )


def _line_out(line: AppliedLine) -> AppliedLineOut:
    allocation, settlement = line.allocation, line.settlement
    return AppliedLineOut(
        allocation_id=allocation.id,
        kind=settlement.kind,
        settlement_id=settlement.id,
        settlement_label=settlement.external_id,
        invoice_id=allocation.invoice_id,
        invoice_reference=allocation.invoice_reference,
        unresolved_reason=allocation.unresolved_reason,
        amount=to_text(allocation.amount, settlement.currency),
        applied_on=allocation.applied_on,
        effective_on=line.effective_on,
        ended_on=line.ended_on,
        counted=line.counted,
    )


def ledger_for(ctx: Context, as_of: date | None) -> Ledger:
    return load_ledger(ctx.session, as_of or ctx.today)


def _sums(items: list[tuple[str, int, int]]) -> list[CurrencySumOut]:
    sums: dict[str, list[int]] = {}
    for currency, amount, open_amount in items:
        pair = sums.setdefault(currency, [0, 0])
        pair[0] += amount
        pair[1] += open_amount
    return [
        CurrencySumOut(currency=c, amount=to_text(a, c), open_amount=to_text(o, c))
        for c, (a, o) in sorted(sums.items())
    ]


def _matches(query: str | None, *values: str | None) -> bool:
    if not query or not query.strip():
        return True
    needle = query.strip().casefold()
    return any(value and needle in value.casefold() for value in values)


def _sorted[T](rows: list[T], key: Callable[[T], Any], descending: bool) -> list[T]:
    """Sort with missing values last, whichever the direction."""
    present = [row for row in rows if key(row) is not None]
    absent = [row for row in rows if key(row) is None]
    return sorted(present, key=key, reverse=descending) + absent


@router.get("/receivables/summary")
def receivables_summary(ctx: ContextDep, as_of: AsOf = None) -> SummaryOut:
    """Totals per currency. Different currencies are never added together."""
    ledger = ledger_for(ctx, as_of)
    return SummaryOut(
        as_of=ledger.as_of, currencies=[totals_out(t) for t in ledger.totals.values()]
    )


@router.get("/receivables/customers")
def customer_balances(
    ctx: ContextDep,
    as_of: AsOf = None,
    q: str | None = None,
    currency: str | None = None,
    overdue_only: bool = False,
) -> CustomerBalancesOut:
    """One row per customer and currency."""
    ledger = ledger_for(ctx, as_of)
    rows = []
    for customer in ctx.session.scalars(select(Customer).order_by(Customer.name, Customer.id)):
        if not _matches(q, customer.name, customer.code, customer.email):
            continue
        by_currency = ledger.by_customer.get(customer.id, {})
        chosen: list[Totals | None] = [
            t
            for t in by_currency.values()
            if currency in (None, t.currency) and (t.overdue > 0 or not overdue_only)
        ]
        if not by_currency and currency is None and not overdue_only:
            chosen = [None]
        rows += [
            CustomerBalanceOut(
                customer_id=customer.id,
                code=customer.code,
                name=customer.name,
                totals=totals_out(totals) if totals else None,
            )
            for totals in chosen
        ]
    return CustomerBalancesOut(as_of=ledger.as_of, rows=rows)


InvoiceView = Literal["all", "open", "overdue", "paid", "over_applied"]
InvoiceSort = Literal[
    "number", "customer", "issued_on", "due_on", "amount", "outstanding", "days_past_due"
]

_VIEWS: dict[str, Callable[[InvoicePosition], bool]] = {
    "all": lambda p: True,
    "open": lambda p: p.outstanding > 0,
    "overdue": lambda p: p.is_overdue,
    "paid": lambda p: p.outstanding == 0,
    "over_applied": lambda p: p.over_applied > 0,
}


@router.get("/receivables/invoices")
def list_invoices(
    ctx: ContextDep,
    as_of: AsOf = None,
    q: str | None = None,
    view: InvoiceView = "open",
    bucket: Bucket | None = None,
    currency: str | None = None,
    customer_id: int | None = None,
    sort: InvoiceSort = "due_on",
    descending: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvoicesOut:
    ledger = ledger_for(ctx, as_of)
    names = customer_names(ctx.session)
    found = [
        p
        for p in ledger.invoices
        if _VIEWS[view](p)
        and bucket in (None, p.bucket)
        and currency in (None, p.invoice.currency)
        and customer_id in (None, p.invoice.customer_id)
        and _matches(q, p.invoice.number, names[p.invoice.customer_id])
    ]
    keys: dict[str, Callable[[InvoicePosition], Any]] = {
        "number": lambda p: p.invoice.number.casefold(),
        "customer": lambda p: names[p.invoice.customer_id].casefold(),
        "issued_on": lambda p: p.invoice.issued_on,
        "due_on": lambda p: p.invoice.due_on,
        # Amounts only compare within a currency.
        "amount": lambda p: (p.invoice.currency, p.invoice.amount),
        "outstanding": lambda p: (p.invoice.currency, p.outstanding),
        "days_past_due": lambda p: p.days_past_due,
    }
    found = _sorted(found, keys[sort], descending)
    return InvoicesOut(
        as_of=ledger.as_of,
        total=len(found),
        sums=_sums([(p.invoice.currency, p.invoice.amount, p.outstanding) for p in found]),
        rows=[_invoice_row(p, names) for p in found[offset : offset + limit]],
    )


SettlementSort = Literal["external_id", "customer", "dated_on", "amount", "unapplied"]


@router.get("/receivables/settlements")
def list_settlements(
    ctx: ContextDep,
    as_of: AsOf = None,
    q: str | None = None,
    kind: SettlementKind | None = None,
    unapplied_only: bool = False,
    currency: str | None = None,
    sort: SettlementSort = "dated_on",
    descending: bool = True,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SettlementsOut:
    """Payments and credits, with how much of each is applied."""
    ledger = ledger_for(ctx, as_of)
    names = customer_names(ctx.session)
    found = [
        p
        for p in ledger.settlements
        if kind in (None, p.settlement.kind)
        and (p.unapplied > 0 or not unapplied_only)
        and currency in (None, p.settlement.currency)
        and _matches(
            q, p.settlement.external_id, p.settlement.reference, names[p.settlement.customer_id]
        )
    ]
    keys: dict[str, Callable[[SettlementPosition], Any]] = {
        "external_id": lambda p: p.settlement.external_id.casefold(),
        "customer": lambda p: names[p.settlement.customer_id].casefold(),
        "dated_on": lambda p: p.settlement.dated_on,
        "amount": lambda p: (p.settlement.currency, p.settlement.amount),
        "unapplied": lambda p: (p.settlement.currency, p.unapplied),
    }
    found = _sorted(found, keys[sort], descending)
    return SettlementsOut(
        as_of=ledger.as_of,
        total=len(found),
        sums=_sums([(p.settlement.currency, p.settlement.amount, p.unapplied) for p in found]),
        rows=[_settlement_row(p, names) for p in found[offset : offset + limit]],
    )


@router.get("/customers/{customer_id}")
def customer_detail(ctx: ContextDep, customer_id: int, as_of: AsOf = None) -> CustomerDetailOut:
    customer = require(ctx.session, Customer, customer_id, "That customer")
    ledger = ledger_for(ctx, as_of)
    names = {customer.id: customer.name}
    return CustomerDetailOut(
        as_of=ledger.as_of,
        customer=CustomerOut.model_validate(customer, from_attributes=True),
        totals=[totals_out(t) for t in ledger.by_customer.get(customer.id, {}).values()],
        invoices=[
            _invoice_row(p, names)
            for p in reversed(ledger.invoices)
            if p.invoice.customer_id == customer.id
        ],
        settlements=[
            _settlement_row(p, names)
            for p in reversed(ledger.settlements)
            if p.settlement.customer_id == customer.id
        ],
    )


def _exception_ids(ctx: Context, entity_type: str, entity_id: int) -> list[int]:
    return list(
        ctx.session.scalars(
            select(ExceptionLink.exception_id)
            .where(ExceptionLink.entity_type == entity_type, ExceptionLink.entity_id == entity_id)
            .order_by(ExceptionLink.exception_id)
        )
    )


@router.get("/invoices/{invoice_id}")
def invoice_detail(ctx: ContextDep, invoice_id: int, as_of: AsOf = None) -> InvoiceDetailOut:
    """An invoice with every amount applied to it, which explains its outstanding balance."""
    invoice = require(ctx.session, Invoice, invoice_id, "That invoice")
    customer = require(ctx.session, Customer, invoice.customer_id, "That customer")
    ledger = ledger_for(ctx, as_of)
    position = next((p for p in ledger.invoices if p.invoice.id == invoice.id), None)
    return InvoiceDetailOut(
        as_of=ledger.as_of,
        position=_invoice_row(position, {customer.id: customer.name}) if position else None,
        number=invoice.number,
        customer_id=customer.id,
        customer_name=customer.name,
        issued_on=invoice.issued_on,
        due_on=invoice.due_on,
        memo=invoice.memo,
        source_record_id=invoice.source_record_id,
        version=invoice.version,
        reversed_on=invoice.reversed_on,
        lines=[_line_out(line) for line in position.lines] if position else [],
        exception_ids=_exception_ids(ctx, "invoice", invoice.id),
    )


@router.get("/settlements/{kind}/{settlement_id}")
def settlement_detail(
    ctx: ContextDep, kind: SettlementKind, settlement_id: int, as_of: AsOf = None
) -> SettlementDetailOut:
    """A payment or credit with every invoice that it is applied to."""
    record: Payment | Credit
    if kind is SettlementKind.PAYMENT:
        record = require(ctx.session, Payment, settlement_id, "That payment")
        dated_on, method, note = record.received_on, record.method, record.reference
    else:
        record = require(ctx.session, Credit, settlement_id, "That credit")
        dated_on, method, note = record.issued_on, None, record.reason
    customer = require(ctx.session, Customer, record.customer_id, "That customer")
    ledger = ledger_for(ctx, as_of)
    position = next(
        (
            p
            for p in ledger.settlements
            if (p.settlement.kind, p.settlement.id) == (kind, record.id)
        ),
        None,
    )
    return SettlementDetailOut(
        as_of=ledger.as_of,
        position=_settlement_row(position, {customer.id: customer.name}) if position else None,
        kind=kind,
        external_id=record.external_id,
        customer_id=customer.id,
        customer_name=customer.name,
        dated_on=dated_on,
        method=method,
        note=note,
        source_record_id=record.source_record_id,
        version=record.version,
        reversed_on=record.reversed_on,
        lines=[_line_out(line) for line in position.lines] if position else [],
        exception_ids=_exception_ids(ctx, kind.value, record.id),
    )
