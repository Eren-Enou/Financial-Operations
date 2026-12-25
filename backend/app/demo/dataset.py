"""Synthetic books as CSV text. Every name, number and amount is made up.

The same date always gives the same files. Dates are relative to it, so the demo shows a
believable mix of current and overdue invoices whenever it's created.
"""

import csv
import io
import random
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.money import to_text

Row = list[str]

CUSTOMER_HEAD = ["customer_id", "customer_name", "email", "phone", "payment_terms_days"]
INVOICE_HEAD = [
    "invoice_number", "customer_id", "invoice_date", "due_date", "amount", "currency", "memo",
    "void_date",
]  # fmt: skip
_APPLIED = ["invoice_number", "applied_amount", "applied_date"]
PAYMENT_HEAD = [
    "payment_id", "customer_id", "payment_date", "payment_amount", "currency", "method",
    "reference", *_APPLIED,
]  # fmt: skip
CREDIT_HEAD = [
    "credit_id", "customer_id", "credit_date", "credit_amount", "currency", "reason", *_APPLIED,
]  # fmt: skip

# Name, terms, and how late the customer tends to pay, in days. None: hardly ever pays.
CUSTOMERS: list[tuple[str, int, int | None]] = [
    ("Alder Creek Bakery", 30, -4),
    ("Bluestem Landscaping", 30, 12),
    ("Cedar Hollow Veterinary", 30, 2),
    ("Dunmore Print Works", 45, 25),
    ("Eastgate Auto Repair", 30, 41),
    ("Fernwood Dental Studio", 30, -2),
    ("Gable & Finch Architects", 60, 9),
    ("Harrow Street Deli", 15, 18),
    ("Ironbark Fitness", 30, None),
    ("Juniper Lane Childcare", 30, 0),
    ("Kestrel Courier Co.", 30, 33),
    ("Larkspur Event Hire", 30, 6),
    ("Millrace Brewing", 45, 15),
    ("Northfold Plumbing", 30, 55),
    ("Oakmoor Physiotherapy", 30, 1),
    ("Pinecrest Property Care", 60, 20),
    ("Quillon Bookshop", 30, -6),
    ("Redthorn Electrical", 30, None),
]
_MEMOS = ["Monthly service", "Supplies", "Equipment rental", "Consulting", "Maintenance visit"]
_METHODS = ["Check", "ACH", "Card"]


@dataclass
class Dataset:
    customers: list[Row] = field(default_factory=list)
    # Two files each: the books up to last month, and what came since.
    invoices: tuple[list[Row], list[Row]] = field(default_factory=lambda: ([], []))
    payments: tuple[list[Row], list[Row]] = field(default_factory=lambda: ([], []))
    credits: list[Row] = field(default_factory=list)


def to_csv(head: Row, rows: list[Row]) -> bytes:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows([head, *rows])
    return out.getvalue().encode()


def build(today: date) -> Dataset:
    rng = random.Random(4127)
    data = Dataset()
    split = today - timedelta(days=30)

    def ago(days: int) -> str:
        return (today - timedelta(days=days)).isoformat()

    drafts = []
    for index, (name, terms, delay) in enumerate(CUSTOMERS, 1):
        code = f"CUST-{index:03}"
        slug = "".join(c for c in name.lower() if c.isalpha())
        data.customers.append(
            [code, name, f"accounts@{slug}.example.com", f"555-{100 + index:04}", str(terms)]
        )
        for _ in range(rng.randint(5, 9)):
            drafts.append((today - timedelta(days=rng.randint(3, 210)), code, terms, delay))
    drafts.sort(key=lambda d: (d[0], d[1]))

    payment_number = 7000
    for number, (issued, code, terms, delay) in enumerate(drafts, 10401):
        amount = rng.randrange(8_500, 480_000, 25)
        due = issued + timedelta(days=terms)
        data.invoices[issued > split].append(
            [f"INV-{number}", code, issued.isoformat(), due.isoformat(),
             to_text(amount, "USD"), "USD", rng.choice(_MEMOS), ""]
        )  # fmt: skip
        if delay is None and rng.random() < 0.8:
            continue
        paid_on = due + timedelta(days=(delay or 0) + rng.randint(-3, 9))
        if paid_on > today or paid_on < issued:
            continue
        paid = amount if rng.random() < 0.86 else rng.randrange(amount // 4, amount * 3 // 4)
        payment_number += 1
        method = rng.choice(_METHODS)
        data.payments[paid_on > split].append(
            [f"PMT-{payment_number}", code, paid_on.isoformat(), to_text(paid, "USD"), "USD",
             method, f"{method.upper()}-{rng.randrange(10_000, 99_999)}", f"INV-{number}",
             to_text(paid, "USD"), ""]
        )  # fmt: skip

    # Situations that the exception rules should find.
    recent_invoices, recent_payments = data.invoices[1], data.payments[1]
    twin = ["INV-10990", "CUST-004", ago(24), ago(-21), "1284.60", "USD", "Print run, spring", ""]
    recent_invoices += [
        twin,
        list(twin),  # The same invoice entered twice.
        ["INV-10991", "CUST-012", ago(18), ago(-12), "935.00", "USD", "Marquee hire", ""],
        ["INV-10992", "CUST-012", ago(18), ago(-12), "935.00", "USD", "Marquee hire", ""],
        [
            "INV-10993",
            "CUST-016",
            ago(21),
            "",
            "2140.00",
            "USD",
            "Gutter repairs",
            "",
        ],  # No due date.
        ["INV-10994", "CUST-007", ago(16), ago(-44), "600.00", "USD", "Site survey", ""],
        [
            "INV-10995",
            "CUST-013",
            ago(12),
            ago(-33),
            "1875.50",
            "CAD",
            "Keg cleaning, Vancouver",
            "",
        ],
        # Rows that can't be imported.
        ["INV-10996", "CUST-099", ago(10), ago(-20), "410.00", "USD", "Unknown customer", ""],
        ["INV-10997", "CUST-002", ago(9), ago(-21), "", "USD", "Amount left blank", ""],
    ]

    def pay(id: str, code: str, days: int, amount: str, how: str, ref: str, *to: str) -> Row:
        return [id, code, ago(days), amount, "USD", how, ref, *(to or ("", "")), ""]

    recent_payments += [
        pay("PMT-7901", "CUST-010", 9, "745.20", "ACH", "ACH-55810"),  # The same money twice?
        pay("PMT-7902", "CUST-010", 8, "745.20", "ACH", "ACH-55810"),
        pay("PMT-7903", "CUST-014", 14, "1500.00", "Check", "CHECK-20931"),  # Not applied yet.
        pay("PMT-7904", "CUST-007", 5, "650.00", "ACH", "ACH-56002", "INV-10994", "650.00"),
        pay("PMT-7905", "CUST-011", 6, "380.00", "Card", "CARD-71120", "INV-1O466", "380.00"),
        pay("PMT-7906", "CUST-015", 4, "500.00", "ACH", "ACH-56117", "INV-10991", "500.00"),
        pay("PMT-7907", "CUST-005", 3, "900.00", "Check", ""),  # No reference.
    ]
    overdue = next(row for row in data.invoices[0] if row[1] == "CUST-009")
    data.credits += [
        ["CR-501", "CUST-009", ago(20), "125.00", "USD", "Damaged goods", overdue[0], "125.00", ""],
        ["CR-502", "CUST-002", ago(11), "210.00", "USD", "Billing correction", "", "", ""],
    ]
    return data


def corrections(data: Dataset) -> list[Row]:
    """A newer export of three invoices: one amount, one due date, and one voided copy."""
    recent = {row[0]: row for row in data.invoices[1]}
    amount = [*recent["INV-10992"]]
    amount[4] = "953.00"
    due = [*recent["INV-10993"]]
    due[3] = (date.fromisoformat(due[2]) + timedelta(days=60)).isoformat()
    twin = recent["INV-10990"]
    # Voided from its own date: the second copy was entered by mistake and never counted.
    return [amount, due, twin, [*twin[:-1], twin[2]]]


AGING_HEAD = [
    "customer_id", "customer_name", "report_date", "currency", "current", "days_1_30",
    "days_31_60", "days_61_90", "days_over_90", "total",
]  # fmt: skip


def aging_report(balances: dict[str, tuple[str, list[int]]], today: date) -> list[Row]:
    """Another system's aging report: mostly the same balances, and a few that differ.

    `balances` holds each customer's name and aging buckets, in cents.
    """
    changed = {code: (name, [*buckets]) for code, (name, buckets) in balances.items()}
    # The accounting system has INV-10990 once, takes off a payment that isn't applied here,
    # and knows CUST-011 under another ID.
    changed["CUST-004"][1][0] -= 128460
    changed["CUST-014"][1][-1] -= 150000
    changed["CUST-111"] = changed.pop("CUST-011")
    changed["CUST-031"] = ("Silverbirch Cabinetry", [41000, 0, 0, 0, 0])
    changed.pop("CUST-016")

    def row(code: str, name: str, buckets: list[int]) -> Row:
        cells = [to_text(cents, "USD") for cents in (*buckets, sum(buckets))]
        return [code, name, today.isoformat(), "USD", *cells]

    rows = [row(code, name, buckets) for code, (name, buckets) in sorted(changed.items())]
    sums = [sum(column) for column in zip(*(b for _, b in changed.values()), strict=True)]
    return [*rows, row("TOTAL", "", sums)]


SMALL_CUSTOMERS = [
    ["J-01", "Saltmarsh Surf School", "books@saltmarsh.example.com", "555-0301", "30"],
    ["J-02", "Tamarind Kitchen", "office@tamarind.example.com", "555-0302", "15"],
    ["J-03", "Umber Pottery", "hello@umber.example.com", "555-0303", "30"],
]


def small_invoices(today: date) -> list[Row]:
    """The second organization's books, small enough to check by eye."""

    def ago(days: int) -> str:
        return (today - timedelta(days=days)).isoformat()

    return [
        ["A-100", "J-01", ago(70), ago(40), "1450.00", "USD", "Board storage", ""],
        ["A-101", "J-02", ago(25), ago(10), "320.75", "USD", "Menu printing", ""],
        ["A-102", "J-03", ago(5), ago(-25), "88.00", "USD", "Kiln inspection", ""],
    ]
