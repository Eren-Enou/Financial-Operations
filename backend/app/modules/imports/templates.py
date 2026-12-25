"""The CSV templates: which fields each record type has, and which column names mean them."""

import re
from dataclasses import dataclass

from app.modules.imports.types import RecordType


@dataclass(frozen=True, slots=True)
class Column:
    name: str
    label: str
    required: bool
    description: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Template:
    record_type: str
    label: str
    description: str
    columns: tuple[Column, ...]

    def column(self, name: str) -> Column:
        return next(column for column in self.columns if column.name == name)


_CUSTOMER_ID = Column(
    "customer_id",
    "Customer ID",
    True,
    "The customer's identifier in your accounting system. It must match the customers file.",
    ("customer_code", "customer_no", "customer_number", "account_number", "client_id"),
)
_CURRENCY = Column(
    "currency",
    "Currency",
    False,
    "Three-letter code such as USD. When blank, the organization's currency is used and noted.",
    ("currency_code", "ccy"),
)


def _reversal_column(name: str, label: str, record: str, *aliases: str) -> Column:
    return Column(
        name,
        label,
        False,
        f"The day on which the {record} was voided or reversed. It counts until the day before. "
        f"Use the {record}'s own date if it never counted. Leave blank if it is valid.",
        aliases,
    )


def _applied_columns(record: str) -> tuple[Column, ...]:
    return (
        Column(
            "invoice_number",
            "Invoice number",
            False,
            f"The invoice that this {record} is applied to. Leave blank if it is unapplied. "
            f"For a {record} split over several invoices, repeat the row once per invoice.",
            ("invoice_no", "invoice_num", "invoice", "applied_to", "invoice_id"),
        ),
        Column(
            "applied_amount",
            "Applied amount",
            False,
            "How much of it goes to that invoice. Required when an invoice number is given.",
            ("amount_applied", "allocated_amount", "allocation"),
        ),
        Column(
            "applied_date",
            "Applied date",
            False,
            f"When it was applied. When blank, the {record}'s own date is used.",
            ("date_applied", "application_date"),
        ),
    )


TEMPLATES: dict[RecordType, Template] = {
    RecordType.CUSTOMERS: Template(
        RecordType.CUSTOMERS,
        "Customers",
        "Import customers first. Invoices, payments and credits refer to them.",
        (
            _CUSTOMER_ID,
            Column(
                "customer_name",
                "Customer name",
                True,
                "The name to show.",
                ("name", "customer", "company", "company_name"),
            ),
            Column(
                "email",
                "Email",
                False,
                "Where to send billing questions.",
                ("email_address", "billing_email"),
            ),
            Column("phone", "Phone", False, "Contact number.", ("phone_number", "telephone")),
            Column(
                "payment_terms_days",
                "Payment terms (days)",
                False,
                "Whole days, such as 30 for net 30.",
                ("terms", "terms_days", "net_days", "payment_terms"),
            ),
        ),
    ),
    RecordType.INVOICES: Template(
        RecordType.INVOICES,
        "Invoices",
        "One row per invoice, with its original amount, not its open balance.",
        (
            Column(
                "invoice_number",
                "Invoice number",
                True,
                "The number shown on the invoice.",
                (
                    "invoice_no",
                    "invoice_num",
                    "invoice",
                    "invoice_id",
                    "num",
                    "doc_number",
                    "number",
                ),
            ),
            _CUSTOMER_ID,
            Column(
                "invoice_date",
                "Invoice date",
                True,
                "When the invoice was issued.",
                ("date", "issue_date", "issued_on", "txn_date"),
            ),
            Column(
                "due_date",
                "Due date",
                False,
                "When payment is due. An invoice without one is imported, flagged and not aged.",
                ("due", "due_on", "payment_due"),
            ),
            Column(
                "amount",
                "Amount",
                True,
                "The original invoice total, greater than zero.",
                ("invoice_amount", "total", "total_amount", "invoice_total", "original_amount"),
            ),
            _CURRENCY,
            Column("memo", "Memo", False, "Free text.", ("description", "notes", "po_number")),
            _reversal_column(
                "void_date", "Void date", "invoice", "voided_on", "date_voided", "cancelled_on"
            ),
        ),
    ),
    RecordType.PAYMENTS: Template(
        RecordType.PAYMENTS,
        "Payments",
        "One row per payment, or one per invoice that it is applied to.",
        (
            Column(
                "payment_id",
                "Payment ID",
                True,
                "The payment's unique identifier in your accounting system.",
                (
                    "payment_no",
                    "payment_number",
                    "transaction_id",
                    "trans_no",
                    "receipt_no",
                    "receipt_number",
                ),
            ),
            _CUSTOMER_ID,
            Column(
                "payment_date",
                "Payment date",
                True,
                "When the payment was received.",
                ("date", "received_date", "date_received", "received_on", "txn_date"),
            ),
            Column(
                "payment_amount",
                "Payment amount",
                True,
                "The whole payment, even when it is split.",
                ("amount", "total", "total_amount", "amount_received"),
            ),
            _CURRENCY,
            Column(
                "method", "Method", False, "Such as check, ACH or card.", ("payment_method", "type")
            ),
            Column(
                "reference",
                "Reference",
                False,
                "Check number or bank trace number.",
                ("reference_no", "reference_number", "ref", "check_no", "check_number", "memo"),
            ),
            *_applied_columns("payment"),
            _reversal_column(
                "reversal_date",
                "Reversal date",
                "payment",
                "reversed_on",
                "date_reversed",
                "returned_on",
                "void_date",
            ),
        ),
    ),
    RecordType.CREDITS: Template(
        RecordType.CREDITS,
        "Credits",
        "One row per credit memo, or one per invoice that it is applied to.",
        (
            Column(
                "credit_id",
                "Credit ID",
                True,
                "The credit memo's number.",
                ("credit_no", "credit_number", "credit_memo", "credit_memo_no"),
            ),
            _CUSTOMER_ID,
            Column(
                "credit_date",
                "Credit date",
                True,
                "When the credit was issued.",
                ("date", "issue_date", "issued_on", "txn_date"),
            ),
            Column(
                "credit_amount",
                "Credit amount",
                True,
                "The whole credit as a positive number.",
                ("amount", "total", "total_amount"),
            ),
            _CURRENCY,
            Column(
                "reason", "Reason", False, "Why it was issued.", ("description", "memo", "notes")
            ),
            *_applied_columns("credit"),
            _reversal_column("void_date", "Void date", "credit", "voided_on", "date_voided"),
        ),
    ),
}


def _key(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.casefold()).strip("_")


def suggest_mapping(template: Template, headers: list[str]) -> dict[str, str | None]:
    """Match file headers to template fields by name. Each header is suggested at most once."""
    by_key = {_key(header): header for header in reversed(headers)}
    used: set[str] = set()
    mapping: dict[str, str | None] = {}
    columns = template.columns
    # Exact names win over aliases, whatever the order of the fields.
    for column in columns:
        header = by_key.get(column.name)
        mapping[column.name] = header
        if header is not None:
            used.add(header)
    for column in columns:
        if mapping[column.name] is None:
            for alias in column.aliases:
                header = by_key.get(alias)
                if header is not None and header not in used:
                    mapping[column.name] = header
                    used.add(header)
                    break
    return mapping
