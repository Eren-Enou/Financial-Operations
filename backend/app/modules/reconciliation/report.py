"""Reads a customer aging summary. Knows the file, and nothing about the calculated balances.

The user states the reporting date, the currency and what the balances mean. The file can
confirm those, but a file that contradicts them is refused as a whole: comparing part of a
report that mixes currencies or dates would look like a result and wouldn't be one.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from app.errors import DomainError
from app.modules.imports.cells import RowReader, raw_row
from app.modules.imports.csv_reader import CsvFile
from app.modules.imports.templates import Column, Template
from app.modules.imports.types import DateFormat, Issue, Severity
from app.money import display


class Basis(StrEnum):
    """What a customer's balance in the report means."""

    OPEN_INVOICES = "open_invoices"  # What is unpaid on invoices.
    NET = "net_of_unapplied"  # The same, less payments and credits not applied yet.


class AgedBy(StrEnum):
    DUE_DATE = "due_date"
    INVOICE_DATE = "invoice_date"
    UNKNOWN = "unknown"


class ReportRowStatus(StrEnum):
    USABLE = "usable"
    DUPLICATE = "duplicate"  # The customer is on several rows. None of them is chosen.
    REJECTED = "rejected"
    REPORT_TOTAL = "report_total"


BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90")

AGING_TEMPLATE = Template(
    "aging_summary",
    "Customer aging summary",
    "One row per customer, from your accounting system's aging report.",
    (
        Column(
            "customer_id",
            "Customer ID",
            True,
            "The same identifier as in the customers file. Names aren't used to match.",
            ("customer_code", "customer_no", "customer_number", "account_number", "client_id"),
        ),
        Column(
            "customer_name",
            "Customer name",
            False,
            "Shown next to the ID.",
            ("customer", "name", "client"),
        ),
        Column(
            "report_date",
            "Reporting date",
            False,
            "When present, every row must show the reporting date that you chose.",
            ("as_of", "as_of_date", "aging_date"),
        ),
        Column(
            "currency",
            "Currency",
            False,
            "When present, every row must show the currency that you chose.",
            ("currency_code", "ccy"),
        ),
        Column("current", "Current", False, "Not due yet.", ("not_due", "current_due")),
        Column("days_1_30", "1 to 30 days", False, "Overdue.", ("1_30", "1_30_days")),
        Column("days_31_60", "31 to 60 days", False, "Overdue.", ("31_60", "31_60_days")),
        Column("days_61_90", "61 to 90 days", False, "Overdue.", ("61_90", "61_90_days")),
        Column(
            "days_over_90",
            "Over 90 days",
            False,
            "Overdue.",
            ("over_90", "90", "91_and_over", "over_90_days", "91", "90_days"),
        ),
        Column(
            "total",
            "Balance",
            True,
            "The customer's total balance. Zero and negative balances are allowed.",
            ("balance", "total_balance", "open_balance", "balance_due", "total_due", "amount_due"),
        ),
    ),
)


@dataclass(slots=True)
class ReportRow:
    number: int
    raw: dict[str, str]
    issues: list[Issue]
    status: ReportRowStatus = ReportRowStatus.USABLE
    code: str | None = None
    name: str | None = None
    balance: int | None = None
    buckets: dict[str, int | None] | None = None


@dataclass(slots=True)
class ParsedReport:
    rows: list[ReportRow]
    stated_total: int | None = None
    notices: list[Issue] = field(default_factory=list)


def _is_total_row(row: ReportRow, mapping: dict[str, str | None]) -> bool:
    """Reports often end with a total. It is a check on the rows, not a customer."""
    for name in ("customer_id", "customer_name"):
        header = mapping.get(name)
        text = row.raw.get(header, "").strip().casefold().rstrip(":") if header else ""
        if text:
            return text in ("total", "totals", "grand total", "report total")
    return False


def parse_report(
    csv_file: CsvFile,
    mapping: dict[str, str | None],
    *,
    date_format: DateFormat,
    as_of: date,
    currency: str,
) -> ParsedReport:
    missing = [c.label for c in AGING_TEMPLATE.columns if c.required and not mapping.get(c.name)]
    if missing:
        raise DomainError(
            "column_not_mapped",
            f"Choose the column for: {', '.join(missing)}. The first row of the file must hold "
            "the column names, so remove any title lines above it.",
            {"headers": csv_file.headers, "mapping": mapping},
        )
    report = ParsedReport([], notices=list(csv_file.notices))
    other_currencies: dict[str, list[int]] = defaultdict(list)
    other_dates: dict[str, list[int]] = defaultdict(list)
    total_rows: list[ReportRow] = []

    for csv_row in csv_file.rows:
        raw, issues = raw_row(csv_file.headers, csv_row.cells)
        row = ReportRow(csv_row.number, raw, issues)
        report.rows.append(row)
        reader = RowReader(raw, AGING_TEMPLATE, mapping, date_format, issues)

        stated = reader.text("currency", max_length=20)
        if stated is not None and stated.upper() != currency:
            other_currencies[stated.upper()].append(row.number)
        if (stated_on := reader.date("report_date")) and stated_on != as_of:
            other_dates[stated_on.isoformat()].append(row.number)

        is_total = _is_total_row(row, mapping)
        if not is_total:
            row.code = reader.text("customer_id", required=True, max_length=100)
            row.name = reader.text("customer_name")
        row.balance = reader.amount("total", currency, required=True, signed=True)
        if any(mapping.get(name) for name in BUCKETS):
            row.buckets = {
                name: reader.amount(name, currency, signed=True)
                for name in BUCKETS
                if mapping.get(name)
            }
        if any(issue.severity is Severity.ERROR for issue in issues):
            row.status = ReportRowStatus.REJECTED
            row.balance = None
            continue
        _check_buckets(row, currency)
        if is_total:
            row.status = ReportRowStatus.REPORT_TOTAL
            total_rows.append(row)

    _refuse_mixed("currency", currency, other_currencies)
    _refuse_mixed("reporting date", as_of.isoformat(), other_dates)
    _mark_duplicates(report.rows)
    _check_stated_total(report, total_rows, currency)
    if not any(row.status is ReportRowStatus.USABLE for row in report.rows):
        problems = [i.message for row in report.rows for i in row.issues]
        raise DomainError(
            "no_usable_rows",
            "No row of this file has a customer ID and a readable balance. "
            + (f"First problem: {problems[0]}" if problems else ""),
            {"headers": csv_file.headers, "mapping": mapping},
        )
    return report


def _refuse_mixed(what: str, chosen: str, others: dict[str, list[int]]) -> None:
    if not others:
        return
    found = "; ".join(
        f"{value} on row {', '.join(map(str, rows[:5]))}{' and more' if len(rows) > 5 else ''}"
        for value, rows in sorted(others.items())
    )
    raise DomainError(
        f"mixed_{what.replace(' ', '_')}",
        f"You chose the {what} {chosen}, but the file has {found}. Nothing was compared. Export "
        f"one report for each {what}, or choose the one that the file is for.",
    )


def _check_buckets(row: ReportRow, currency: str) -> None:
    """The aging columns must add up to the balance. A blank one is unknown, not zero."""
    if row.buckets is None or row.balance is None or len(row.buckets) < len(BUCKETS):
        return
    amounts = [amount for amount in row.buckets.values() if amount is not None]
    if len(amounts) == len(BUCKETS) and sum(amounts) != row.balance:
        row.issues.append(
            Issue(
                "buckets_do_not_add_up",
                f"The aging columns add up to {display(sum(amounts), currency)}, but the balance "
                f"is {display(row.balance, currency)}. The balance is used.",
                Severity.WARNING,
                "total",
            )
        )


def _mark_duplicates(rows: list[ReportRow]) -> None:
    by_code: dict[str, list[ReportRow]] = defaultdict(list)
    for row in rows:
        if row.code is not None and row.status is ReportRowStatus.USABLE:
            by_code[row.code].append(row)
    for code, group in by_code.items():
        if len(group) < 2:
            continue
        numbers = ", ".join(str(row.number) for row in group)
        for row in group:
            row.status = ReportRowStatus.DUPLICATE
            row.issues.append(
                Issue(
                    "duplicate_customer",
                    f"Customer {code!r} is on rows {numbers}. It isn't known if these are parts of "
                    "one balance or a repeat, so none of them is compared.",
                    field="customer_id",
                )
            )


def _check_stated_total(report: ParsedReport, total_rows: list[ReportRow], currency: str) -> None:
    if len(total_rows) != 1:
        if total_rows:
            report.notices.append(
                Issue(
                    "several_totals",
                    "The report has several total rows, so none of them is checked.",
                    Severity.WARNING,
                )
            )
        return
    report.stated_total = total_rows[0].balance
    assert report.stated_total is not None
    listed = sum(
        row.balance
        for row in report.rows
        if row.balance is not None
        and row.status in (ReportRowStatus.USABLE, ReportRowStatus.DUPLICATE)
    )
    if listed != report.stated_total:
        report.notices.append(
            Issue(
                "total_does_not_add_up",
                f"The report's own total is {display(report.stated_total, currency)}, but its "
                f"readable rows add up to {display(listed, currency)}. Rows may be missing or "
                "unreadable.",
                Severity.WARNING,
            )
        )
