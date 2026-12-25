"""The exception rules. Deterministic: the same records and date always give the same findings.

A rule reads the ledger and reports. It never deletes, merges or corrects a record.

A fingerprint names what a finding is about, not the evidence for it. A third copy of a
duplicate invoice belongs to the same problem, so it must not start a new history.

`confirmed` means that the records themselves prove the condition, such as arithmetic that
doesn't add up. `potential` means that the records look wrong and a person has to judge.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from app.modules.receivables.ledger import (
    AllocationFact,
    Bucket,
    InvoiceFact,
    Ledger,
    SettlementFact,
    SettlementKind,
)
from app.money import display


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Classification(StrEnum):
    CONFIRMED = "confirmed"
    POTENTIAL = "potential"


@dataclass(frozen=True, slots=True)
class RuleSettings:
    """The thresholds. Changing one changes what is reported, never what is recorded."""

    duplicate_payment_window_days: int = 3


@dataclass(frozen=True, slots=True)
class Finding:
    rule_id: str
    fingerprint: str  # Names the problem, so it's recognized next time.
    title: str
    explanation: str
    severity: Severity
    classification: Classification
    customer_id: int
    amount: int | None
    currency: str | None
    records: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    name: str
    description: str
    classification: str
    check: Callable[[Ledger, RuleSettings], Iterator[Finding]]


def _days(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"


def _listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


# --- Potential duplicate invoices ------------------------------------------------------------


def _duplicate_invoices(ledger: Ledger, _settings: RuleSettings) -> Iterator[Finding]:
    invoices = [position.invoice for position in ledger.invoices]
    reported: set[tuple[int, ...]] = set()

    def finding(group: list[InvoiceFact], identity: str, why: str, severity: Severity) -> Finding:
        ids = tuple(sorted(invoice.id for invoice in group))
        currency = group[0].currency
        # If all but the largest are copies, this much is overstated.
        at_risk = sum(i.amount for i in group) - max(i.amount for i in group)
        numbers = _listed(sorted({invoice.number for invoice in group}))
        details = "; ".join(
            f"{i.number} of {i.issued_on} for {display(i.amount, i.currency)}" for i in group
        )
        return Finding(
            rule_id="AR-DUP-INV",
            fingerprint=f"AR-DUP-INV:{identity}",
            title=f"Possible duplicate invoice {numbers}",
            explanation=(
                f"{len(group)} invoices for this customer {why}: {details}. If they are copies, "
                f"receivables are overstated by up to {display(at_risk, currency)}. "
                "Compare them with the original documents."
            ),
            severity=severity,
            classification=Classification.POTENTIAL,
            customer_id=group[0].customer_id,
            amount=at_risk,
            currency=currency,
            records=tuple(("invoice", i) for i in ids),
        )

    by_number: dict[tuple[int, str, str], list[InvoiceFact]] = defaultdict(list)
    for invoice in invoices:
        by_number[(invoice.customer_id, invoice.number_key, invoice.currency)].append(invoice)
    for (customer_id, number, currency), group in by_number.items():
        if len(group) > 1:
            reported.add(tuple(sorted(invoice.id for invoice in group)))
            identity = f"number:{customer_id}:{currency}:{number}"
            yield finding(group, identity, "share the same number", Severity.HIGH)

    by_content: dict[tuple[int, date, int, str], list[InvoiceFact]] = defaultdict(list)
    for invoice in invoices:
        key = (invoice.customer_id, invoice.issued_on, invoice.amount, invoice.currency)
        by_content[key].append(invoice)
    for (customer_id, issued_on, amount, currency), group in by_content.items():
        if len(group) > 1 and tuple(sorted(i.id for i in group)) not in reported:
            yield finding(
                group,
                f"amount-date:{customer_id}:{currency}:{issued_on}:{amount}",
                "have the same date and amount under different numbers",
                Severity.MEDIUM,
            )


# --- Potential duplicate payments ------------------------------------------------------------


def _reference_key(reference: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (reference or "").upper())


def _duplicate_payments(ledger: Ledger, settings: RuleSettings) -> Iterator[Finding]:
    groups: dict[tuple[int, int, str], list[SettlementFact]] = defaultdict(list)
    for position in ledger.settlements:
        payment = position.settlement
        if payment.kind is SettlementKind.PAYMENT:
            groups[(payment.customer_id, payment.amount, payment.currency)].append(payment)

    window = settings.duplicate_payment_window_days
    for (customer_id, amount, currency), payments in groups.items():
        payments.sort(key=lambda p: (p.dated_on, p.id))
        clusters: dict[tuple[int, ...], tuple[list[SettlementFact], str, str, Severity]] = {}
        prefix = f"{customer_id}:{currency}:{amount}"

        by_reference: dict[str, list[SettlementFact]] = defaultdict(list)
        for payment in payments:
            if key := _reference_key(payment.reference):
                by_reference[key].append(payment)
        for key, same in by_reference.items():
            if len(same) > 1:
                why = f"with the same reference ({same[0].reference})"
                identity = f"reference:{prefix}:{key}"
                clusters[tuple(p.id for p in same)] = (same, identity, why, Severity.HIGH)

        runs = [[payments[0]]]
        for payment in payments[1:]:
            if (payment.dated_on - runs[-1][-1].dated_on).days <= window:
                runs[-1].append(payment)
            else:
                runs.append([payment])
        for run in runs:
            if len(run) > 1:
                why = f"within {_days(window)} of each other"
                identity = f"near:{prefix}:{min(p.id for p in run)}"
                clusters.setdefault(tuple(p.id for p in run), (run, identity, why, Severity.MEDIUM))

        for ids, (cluster, identity, why, severity) in clusters.items():
            at_risk = amount * (len(cluster) - 1)
            details = "; ".join(
                f"{p.external_id} on {p.dated_on}"
                + (f" (reference {p.reference})" if p.reference else " (no reference)")
                for p in cluster
            )
            yield Finding(
                rule_id="AR-DUP-PMT",
                fingerprint=f"AR-DUP-PMT:{identity}",
                title=f"Possible duplicate payment {_listed([p.external_id for p in cluster])}",
                explanation=(
                    f"{len(cluster)} payments of {display(amount, currency)} from this customer "
                    f"{why}: {details}. If one was recorded twice, receivables are understated "
                    f"by {display(at_risk, currency)}. If the customer paid twice, they may be "
                    "owed a refund. Check the bank statement."
                ),
                severity=severity,
                classification=Classification.POTENTIAL,
                customer_id=customer_id,
                amount=at_risk,
                currency=currency,
                records=tuple(("payment", i) for i in sorted(ids)),
            )


# --- Overdue invoices ------------------------------------------------------------------------

_OVERDUE_SEVERITY = {
    Bucket.DAYS_1_30: Severity.LOW,
    Bucket.DAYS_31_60: Severity.MEDIUM,
    Bucket.DAYS_61_90: Severity.HIGH,
    Bucket.DAYS_OVER_90: Severity.CRITICAL,
}


def _overdue_invoices(ledger: Ledger, _settings: RuleSettings) -> Iterator[Finding]:
    for position in ledger.invoices:
        if not position.is_overdue:
            continue
        invoice, days = position.invoice, position.days_past_due
        assert days is not None
        applied = (
            f"{display(position.applied, invoice.currency)} of it is paid or credited"
            if position.applied
            else "nothing has been paid or credited"
        )
        yield Finding(
            rule_id="AR-OVERDUE",
            fingerprint=f"AR-OVERDUE:{invoice.id}",
            title=f"Invoice {invoice.number} is {_days(days)} overdue",
            explanation=(
                f"Invoice {invoice.number} was due on {invoice.due_on}. It was for "
                f"{display(invoice.amount, invoice.currency)}, {applied}, and "
                f"{display(position.outstanding, invoice.currency)} is outstanding."
            ),
            severity=_OVERDUE_SEVERITY[position.bucket],
            classification=Classification.CONFIRMED,
            customer_id=invoice.customer_id,
            amount=position.outstanding,
            currency=invoice.currency,
            records=(("invoice", invoice.id),),
        )


# --- Unapplied payments and credits ----------------------------------------------------------


def _unapplied(kind: SettlementKind) -> Callable[[Ledger, RuleSettings], Iterator[Finding]]:
    rule_id = "AR-UNAPPLIED-PMT" if kind is SettlementKind.PAYMENT else "AR-UNAPPLIED-CR"

    def check(ledger: Ledger, _settings: RuleSettings) -> Iterator[Finding]:
        for position in ledger.settlements:
            settlement = position.settlement
            if settlement.kind is not kind:
                continue
            # Amounts with an unmatched invoice reference are reported by AR-ALLOC, which can
            # say more about them. Reporting them here too would count one problem twice.
            unmatched = sum(
                line.allocation.amount
                for line in position.lines
                if line.allocation.invoice_id is None
            )
            amount = position.unapplied - unmatched
            if amount <= 0:
                continue
            open_total = ledger.by_customer[settlement.customer_id][settlement.currency]
            has_open = open_total.outstanding > 0
            currency = settlement.currency
            yield Finding(
                rule_id=rule_id,
                fingerprint=f"{rule_id}:{settlement.id}",
                title=(
                    f"{kind.capitalize()} {settlement.external_id} has "
                    f"{display(amount, currency)} unapplied"
                ),
                explanation=(
                    f"{kind.capitalize()} {settlement.external_id} of {settlement.dated_on} is for "
                    f"{display(settlement.amount, currency)}, and "
                    f"{display(position.applied, currency)} is applied to invoices. "
                    + (
                        f"This customer has {display(open_total.outstanding, currency)} in open "
                        "invoices that it may belong to."
                        if has_open
                        else "This customer has no open invoices in this currency."
                    )
                ),
                severity=Severity.MEDIUM if has_open else Severity.LOW,
                classification=Classification.CONFIRMED,
                customer_id=settlement.customer_id,
                amount=amount,
                currency=currency,
                records=((kind.value, settlement.id),),
            )

    return check


# --- Missing required financial information --------------------------------------------------


def _missing_information(ledger: Ledger, _settings: RuleSettings) -> Iterator[Finding]:
    for position in ledger.invoices:
        invoice = position.invoice
        if invoice.due_on is None and position.outstanding > 0:
            yield Finding(
                rule_id="AR-MISSING-INFO",
                fingerprint=f"AR-MISSING-INFO:invoice:{invoice.id}:due_date",
                title=f"Invoice {invoice.number} has no due date",
                explanation=(
                    f"{display(position.outstanding, invoice.currency)} is outstanding on invoice "
                    f"{invoice.number}, and it can't be aged without a due date. It is left out "
                    "of the overdue total, so that total may be too low."
                ),
                severity=Severity.HIGH,
                classification=Classification.CONFIRMED,
                customer_id=invoice.customer_id,
                amount=position.outstanding,
                currency=invoice.currency,
                records=(("invoice", invoice.id),),
            )
    for settled in ledger.settlements:
        payment = settled.settlement
        if payment.kind is SettlementKind.PAYMENT and not payment.reference:
            yield Finding(
                rule_id="AR-MISSING-INFO",
                fingerprint=f"AR-MISSING-INFO:payment:{payment.id}:reference",
                title=f"Payment {payment.external_id} has no reference",
                explanation=(
                    f"Payment {payment.external_id} of {display(payment.amount, payment.currency)} "
                    "has no check or trace number, so it's hard to find on a bank statement and "
                    "duplicates are harder to spot."
                ),
                severity=Severity.LOW,
                classification=Classification.CONFIRMED,
                customer_id=payment.customer_id,
                amount=payment.amount,
                currency=payment.currency,
                records=(("payment", payment.id),),
            )


# --- Inconsistent allocations ----------------------------------------------------------------

_UNMATCHED = {
    "invoice_not_found": "no invoice with that number has been imported",
    "invoice_of_other_customer": "that number belongs to an invoice of another customer",
    "ambiguous_invoice_number": "this customer has more than one invoice with that number",
    "currency_mismatch": "that invoice is in another currency",
}


def _inconsistent_allocations(ledger: Ledger, _settings: RuleSettings) -> Iterator[Finding]:
    for settled in ledger.settlements:
        item = settled.settlement
        name = f"{item.kind.capitalize()} {item.external_id}"
        if settled.over_allocated:
            invoices = {
                line.allocation.invoice_id
                for line in settled.lines
                if line.counted and line.allocation.invoice_id is not None
            }
            yield Finding(
                rule_id="AR-ALLOC",
                fingerprint=f"AR-ALLOC:over-allocated:{item.kind}:{item.id}",
                title=f"{name} is applied for more than its amount",
                explanation=(
                    f"{name} is for {display(item.amount, item.currency)}, but "
                    f"{display(settled.applied, item.currency)} is applied to invoices. "
                    "Receivables are understated by "
                    f"{display(settled.over_allocated, item.currency)}."
                ),
                severity=Severity.CRITICAL,
                classification=Classification.CONFIRMED,
                customer_id=item.customer_id,
                amount=settled.over_allocated,
                currency=item.currency,
                records=(
                    (item.kind.value, item.id),
                    *(("invoice", invoice_id) for invoice_id in sorted(invoices)),
                ),
            )
        unmatched: dict[str, list[AllocationFact]] = defaultdict(list)
        for line in settled.lines:
            if line.allocation.invoice_id is None:
                unmatched[line.allocation.invoice_reference.casefold()].append(line.allocation)
        for reference, allocations in unmatched.items():
            allocation = allocations[0]
            amount = sum(a.amount for a in allocations)
            assert allocation.unresolved_reason is not None
            yield Finding(
                rule_id="AR-ALLOC",
                fingerprint=f"AR-ALLOC:unmatched:{item.kind}:{item.id}:{reference}",
                title=(
                    f"{name} refers to invoice {allocation.invoice_reference}, "
                    "which can't be matched"
                ),
                explanation=(
                    f"{display(amount, item.currency)} of {name} is applied to invoice "
                    f"{allocation.invoice_reference} in the source, but "
                    f"{_UNMATCHED[allocation.unresolved_reason]}. The amount is counted as "
                    "unapplied until this is cleared up."
                ),
                severity=Severity.HIGH,
                classification=Classification.CONFIRMED,
                customer_id=item.customer_id,
                amount=amount,
                currency=item.currency,
                records=((item.kind.value, item.id),),
            )
    for position in ledger.invoices:
        invoice = position.invoice
        if position.over_applied:
            sources = {
                (line.settlement.kind.value, line.settlement.id)
                for line in position.lines
                if line.counted
            }
            yield Finding(
                rule_id="AR-ALLOC",
                fingerprint=f"AR-ALLOC:over-applied:{invoice.id}",
                title=f"More is applied to invoice {invoice.number} than it was for",
                explanation=(
                    f"Invoice {invoice.number} is for {display(invoice.amount, invoice.currency)}, "
                    f"but {display(position.applied, invoice.currency)} in payments and credits is "
                    f"applied to it. The extra {display(position.over_applied, invoice.currency)} "
                    "may belong to another invoice, or be owed to the customer."
                ),
                severity=Severity.HIGH,
                classification=Classification.CONFIRMED,
                customer_id=invoice.customer_id,
                amount=position.over_applied,
                currency=invoice.currency,
                records=(("invoice", invoice.id), *sorted(sources)),
            )


RULES: tuple[Rule, ...] = (
    Rule(
        "AR-DUP-INV",
        "Potential duplicate invoices",
        "Invoices of one customer with the same number (ignoring case, spaces and punctuation), "
        "or with the same date and amount.",
        "potential",
        _duplicate_invoices,
    ),
    Rule(
        "AR-DUP-PMT",
        "Potential duplicate payments",
        "Payments of one customer for the same amount with the same reference, or "
        f"{RuleSettings().duplicate_payment_window_days} days apart or less.",
        "potential",
        _duplicate_payments,
    ),
    Rule(
        "AR-OVERDUE",
        "Overdue invoices",
        "Invoices with an outstanding balance after their due date. Severity follows the aging "
        "bucket.",
        "confirmed",
        _overdue_invoices,
    ),
    Rule(
        "AR-UNAPPLIED-PMT",
        "Unapplied payments",
        "Payments that aren't fully applied to invoices.",
        "confirmed",
        _unapplied(SettlementKind.PAYMENT),
    ),
    Rule(
        "AR-UNAPPLIED-CR",
        "Unapplied credits",
        "Credit memos that aren't fully applied to invoices.",
        "confirmed",
        _unapplied(SettlementKind.CREDIT),
    ),
    Rule(
        "AR-MISSING-INFO",
        "Missing required financial information",
        "Open invoices without a due date, and payments without a reference.",
        "confirmed",
        _missing_information,
    ),
    Rule(
        "AR-ALLOC",
        "Inconsistent payment allocations",
        "Payments or credits applied for more than their amount, invoices with more applied than "
        "was billed, and references to invoices that can't be matched.",
        "confirmed",
        _inconsistent_allocations,
    ),
)


def evaluate(ledger: Ledger, settings: RuleSettings | None = None) -> list[Finding]:
    chosen = settings or RuleSettings()
    return [finding for rule in RULES for finding in rule.check(ledger, chosen)]
