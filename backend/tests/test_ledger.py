"""The calculations by themselves, against figures worked out by hand."""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.modules.receivables.ledger import (
    AllocationFact,
    Bucket,
    InvoiceFact,
    InvoiceStatus,
    Ledger,
    SettlementFact,
    SettlementKind,
    bucket_for,
    build_ledger,
    summarize,
)

AS_OF = date(2026, 6, 30)
PAYMENT, CREDIT = SettlementKind.PAYMENT, SettlementKind.CREDIT


def invoice(
    id: int = 1,
    amount: int = 100_00,
    issued: date = date(2026, 5, 1),
    due: date | None = date(2026, 5, 31),
    customer: int = 1,
    currency: str = "USD",
) -> InvoiceFact:
    return InvoiceFact(id, customer, f"INV-{id}", f"INV{id}", issued, due, amount, currency)


def settlement(
    id: int = 1,
    amount: int = 100_00,
    on: date = date(2026, 6, 1),
    kind: SettlementKind = PAYMENT,
    customer: int = 1,
    currency: str = "USD",
) -> SettlementFact:
    return SettlementFact(kind, id, customer, f"S-{id}", on, amount, currency)


def allocation(
    id: int = 1,
    amount: int = 100_00,
    to: int | None = 1,
    of: int = 1,
    kind: SettlementKind = PAYMENT,
    on: date = date(2026, 6, 1),
) -> AllocationFact:
    reason = None if to else "invoice_not_found"
    return AllocationFact(id, kind, of, to, f"INV-{to}", reason, amount, on)


def only(ledger: Ledger):  # type: ignore[no-untyped-def]
    (position,) = ledger.invoices
    return position


@pytest.mark.parametrize(
    ("days_after_due", "bucket"),
    [
        (-30, Bucket.CURRENT),
        (-1, Bucket.CURRENT),
        (0, Bucket.CURRENT),  # Due today is not overdue.
        (1, Bucket.DAYS_1_30),
        (30, Bucket.DAYS_1_30),
        (31, Bucket.DAYS_31_60),
        (60, Bucket.DAYS_31_60),
        (61, Bucket.DAYS_61_90),
        (90, Bucket.DAYS_61_90),
        (91, Bucket.DAYS_OVER_90),
        (400, Bucket.DAYS_OVER_90),
    ],
)
def test_bucket_boundaries(days_after_due: int, bucket: Bucket) -> None:
    assert bucket_for(AS_OF - timedelta(days=days_after_due), AS_OF) is bucket


def test_missing_due_date_is_not_current_and_not_overdue() -> None:
    position = only(build_ledger(AS_OF, [invoice(due=None)], [], []))
    assert position.bucket is Bucket.NO_DUE_DATE
    assert position.days_past_due is None
    assert not position.is_overdue
    assert position.outstanding == 100_00


def test_unpaid_partial_and_paid() -> None:
    def at(paid: int):  # type: ignore[no-untyped-def]
        lines = [allocation(amount=paid)] if paid else []
        return only(build_ledger(AS_OF, [invoice()], [settlement()], lines))

    assert (at(0).status, at(0).outstanding) == (InvoiceStatus.UNPAID, 100_00)
    assert (at(1).status, at(1).outstanding) == (InvoiceStatus.PARTIALLY_PAID, 99_99)
    assert (at(100_00).status, at(100_00).outstanding) == (InvoiceStatus.PAID, 0)
    assert not at(100_00).is_overdue


def test_credit_lowers_the_balance_and_is_kept_apart_from_cash() -> None:
    ledger = build_ledger(
        AS_OF,
        [invoice()],
        [settlement(1, 60_00), settlement(1, 15_00, kind=CREDIT)],
        [allocation(1, 60_00), allocation(2, 15_00, kind=CREDIT)],
    )
    position = only(ledger)
    assert (position.paid, position.credited, position.outstanding) == (60_00, 15_00, 25_00)
    assert ledger.totals["USD"].payments == 60_00
    assert ledger.totals["USD"].credits == 15_00


def test_over_application_never_offsets_another_invoice() -> None:
    ledger = build_ledger(
        AS_OF,
        [invoice(1, 100_00), invoice(2, 50_00)],
        [settlement(amount=130_00)],
        [allocation(amount=130_00)],
    )
    total = ledger.totals["USD"]
    assert ledger.invoices[0].status is InvoiceStatus.OVER_APPLIED
    assert (total.outstanding, total.over_applied) == (50_00, 30_00)
    assert total.net == 20_00
    assert total.difference == 0


def test_reporting_date_before_and_after_the_payment() -> None:
    facts = ([invoice()], [settlement(on=date(2026, 6, 10))], [allocation(on=date(2026, 6, 10))])
    before = build_ledger(date(2026, 6, 9), *facts)
    on_the_day = build_ledger(date(2026, 6, 10), *facts)
    assert only(before).outstanding == 100_00
    assert before.settlements == ()
    assert before.totals["USD"].payments == 0
    assert only(on_the_day).outstanding == 0


def test_invoice_after_the_reporting_date_does_not_exist_yet() -> None:
    assert build_ledger(date(2026, 4, 30), [invoice()], [], []).invoices == ()
    assert len(build_ledger(date(2026, 5, 1), [invoice()], [], []).invoices) == 1


def test_prepayment_is_unapplied_until_the_invoice_is_issued() -> None:
    facts = (
        [invoice(issued=date(2026, 6, 15), due=date(2026, 7, 15))],
        [settlement(on=date(2026, 6, 1))],
        [allocation(on=date(2026, 6, 1))],
    )
    early = build_ledger(date(2026, 6, 14), *facts).totals["USD"]
    assert (early.outstanding, early.unapplied_payments, early.net) == (0, 100_00, -100_00)
    later = build_ledger(date(2026, 6, 15), *facts).totals["USD"]
    assert (later.outstanding, later.unapplied_payments, later.net) == (0, 0, 0)


def test_application_date_later_than_the_payment() -> None:
    facts = ([invoice()], [settlement(on=date(2026, 6, 1))], [allocation(on=date(2026, 6, 20))])
    between = build_ledger(date(2026, 6, 10), *facts).totals["USD"]
    assert (between.outstanding, between.unapplied_payments) == (100_00, 100_00)
    after = build_ledger(date(2026, 6, 20), *facts).totals["USD"]
    assert (after.outstanding, after.unapplied_payments) == (0, 0)


def test_unmatched_reference_lowers_no_invoice() -> None:
    ledger = build_ledger(AS_OF, [invoice()], [settlement()], [allocation(to=None)])
    assert only(ledger).outstanding == 100_00
    assert ledger.settlements[0].unapplied == 100_00


def test_currencies_are_never_added_together() -> None:
    ledger = build_ledger(AS_OF, [invoice(1, 100_00), invoice(2, 70_00, currency="CAD")], [], [])
    assert {c: t.outstanding for c, t in ledger.totals.items()} == {"USD": 100_00, "CAD": 70_00}


def test_reversed_payment_counts_until_the_day_before() -> None:
    paid = replace(settlement(1, 100, date(2026, 2, 1)), reversed_on=date(2026, 3, 1))
    line = allocation(1, 100, on=date(2026, 2, 1))
    facts = ([invoice(1, 100, date(2026, 1, 1))], [paid], [line])
    assert only(build_ledger(date(2026, 2, 28), *facts)).outstanding == 0
    after = build_ledger(date(2026, 3, 1), *facts)
    assert only(after).outstanding == 100
    assert after.settlements == ()
    assert [line.counted for line in only(after).lines] == [False]


def test_payment_of_a_voided_invoice_is_unapplied_again() -> None:
    void = replace(invoice(1, 100, date(2026, 1, 1)), reversed_on=date(2026, 3, 1))
    facts = ([void], [settlement(1, 100, date(2026, 2, 1))], [allocation(1, 100)])
    after = build_ledger(date(2026, 3, 1), *facts)
    assert after.invoices == ()
    assert after.totals["USD"].unapplied_payments == 100
    assert after.totals["USD"].net == -100


def test_void_dated_like_the_invoice_means_that_it_never_counted() -> None:
    void = replace(invoice(1, 100, date(2026, 1, 1)), reversed_on=date(2026, 1, 1))
    assert build_ledger(date(2026, 1, 1), [void], [], []).totals == {}


days = st.dates(date(2026, 1, 1), date(2026, 12, 31))
amounts = st.integers(1, 50_000)
kinds = st.sampled_from([PAYMENT, CREDIT])


@st.composite
def books(draw: st.DrawFn):  # type: ignore[no-untyped-def]
    """Arbitrary records, including over-applied, misdated and unmatched ones."""
    currencies = {1: "USD", 2: "USD", 3: "CAD"}
    invoices = [
        invoice(i, draw(amounts), draw(days), draw(st.none() | days), c, currencies[c])
        for i, c in enumerate(draw(st.lists(st.sampled_from([1, 2, 3]), max_size=6)), 1)
    ]
    settlements = [
        settlement(i, draw(amounts), draw(days), draw(kinds), c, currencies[c])
        for i, c in enumerate(draw(st.lists(st.sampled_from([1, 2, 3]), max_size=6)), 1)
    ]  # fmt: skip
    # Voided and reversed on any day from their own on.
    invoices = [
        replace(i, reversed_on=draw(st.none() | st.dates(i.issued_on, date(2026, 12, 31))))
        for i in invoices
    ]
    settlements = [
        replace(s, reversed_on=draw(st.none() | st.dates(s.dated_on, date(2026, 12, 31))))
        for s in settlements
    ]
    lines = []
    for item in settlements:
        own = [i.id for i in invoices if i.customer_id == item.customer_id]
        for _ in range(draw(st.integers(0, 3))):
            target = draw(st.sampled_from([None, *own]))
            lines.append(
                allocation(len(lines) + 1, draw(amounts), target, item.id, item.kind, draw(days))
            )
    return invoices, settlements, lines


def counts(start: date, reversed_on: date | None, as_of: date) -> bool:
    return start <= as_of and (reversed_on is None or as_of < reversed_on)


@given(books(), days)
def test_positions_always_tie_out_to_the_source_documents(data, as_of: date) -> None:  # type: ignore[no-untyped-def]
    invoices, settlements, lines = data
    ledger = build_ledger(as_of, invoices, settlements, lines)

    for currency, total in ledger.totals.items():
        documents = sum(
            i.amount
            for i in invoices
            if i.currency == currency and counts(i.issued_on, i.reversed_on, as_of)
        ) - sum(
            s.amount
            for s in settlements
            if s.currency == currency and counts(s.dated_on, s.reversed_on, as_of)
        )
        assert total.net == documents
        assert total.difference == 0
        assert sum(total.buckets.values()) == total.outstanding
        assert total.overdue <= total.outstanding

    # Customers add up to the organization, and each one ties out by itself.
    for customer in ledger.by_customer.values():
        assert all(total.difference == 0 for total in customer.values())
    for currency, total in ledger.totals.items():
        parts = [c[currency] for c in ledger.by_customer.values() if currency in c]
        assert sum(p.outstanding for p in parts) == total.outstanding
        assert sum(p.net for p in parts) == total.net
    assert summarize(ledger.invoices, ledger.settlements) == ledger.totals
    # Order of input must not matter.
    assert build_ledger(as_of, invoices[::-1], settlements[::-1], lines[::-1]) == ledger
