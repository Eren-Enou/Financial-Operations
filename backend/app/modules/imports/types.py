"""Vocabulary shared by the import pipeline."""

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any


class RecordType(StrEnum):
    CUSTOMERS = "customers"
    INVOICES = "invoices"
    PAYMENTS = "payments"
    CREDITS = "credits"


class DateFormat(StrEnum):
    """Chosen by the user, never guessed: 03/04/2026 is two different days."""

    ISO = "YYYY-MM-DD"
    US = "MM/DD/YYYY"
    DAY_FIRST = "DD/MM/YYYY"


class BatchStatus(StrEnum):
    PREVIEWED = "previewed"
    COMMITTED = "committed"
    DISCARDED = "discarded"


class RowStatus(StrEnum):
    ACCEPTED = "accepted"  # Imported on commit.
    REJECTED = "rejected"  # Can't be imported as it is.
    CONFLICT = "conflict"  # Disagrees with a record that was imported before.
    ALREADY_IMPORTED = "already_imported"  # Matches one. Nothing to do.
    CORRECTED = "corrected"  # Was a conflict, and a person accepted the change.


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class UnresolvedReason(StrEnum):
    """Why an allocation isn't tied to an invoice."""

    INVOICE_NOT_FOUND = "invoice_not_found"
    OTHER_CUSTOMER = "invoice_of_other_customer"
    AMBIGUOUS = "ambiguous_invoice_number"
    CURRENCY_MISMATCH = "currency_mismatch"


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    message: str
    severity: Severity = Severity.ERROR
    field: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
