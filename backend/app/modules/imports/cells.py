"""Reads one row's cells into typed values, and collects every problem instead of the first."""

import re
from datetime import date

from app.modules.imports.templates import Template
from app.modules.imports.types import DateFormat, Issue, Severity
from app.money import CURRENCY_EXPONENTS, AmountError, parse_amount

_DATE_PATTERNS: dict[DateFormat, tuple[re.Pattern[str], str]] = {
    DateFormat.ISO: (re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})"), "ymd"),
    DateFormat.US: (re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})"), "mdy"),
    DateFormat.DAY_FIRST: (re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})"), "dmy"),
}
# Outside these years a date is far likelier a typo, such as 0225 or 2205, than a real one.
_YEARS = range(1990, 2101)


def parse_date(text: str, date_format: DateFormat) -> date | None:
    pattern, order = _DATE_PATTERNS[date_format]
    match = pattern.fullmatch(text)
    if match is None:
        return None
    parts = dict(zip(order, (int(group) for group in match.groups()), strict=True))
    try:
        parsed = date(parts["y"], parts["m"], parts["d"])
    except ValueError:
        return None
    return parsed if parsed.year in _YEARS else None


def raw_row(headers: list[str], cells: list[str]) -> tuple[dict[str, str], list[Issue]]:
    """Pair cells with headers, keeping their text untouched. A misaligned row is an error."""
    raw = dict(zip(headers, cells, strict=False))
    extra = cells[len(headers) :]
    if any(cell.strip() for cell in extra):
        raw |= {f"(extra {i})": cell for i, cell in enumerate(extra, 1)}
    elif len(cells) >= len(headers):
        return raw, []
    message = (
        f"The row has {len(cells)} values but the file has {len(headers)} columns. "
        "Look for a missing or extra comma."
    )
    return raw, [Issue("misaligned_row", message)]


class RowReader:
    def __init__(
        self,
        raw: dict[str, str],
        template: Template,
        mapping: dict[str, str | None],
        date_format: DateFormat,
        issues: list[Issue],
    ) -> None:
        self._raw = raw
        self._template = template
        self._mapping = mapping
        self._date_format = date_format
        self.issues = issues

    def _cell(self, field: str) -> str:
        header = self._mapping.get(field)
        return self._raw.get(header, "").strip() if header else ""

    def _label(self, field: str) -> str:
        return self._template.column(field).label

    def error(self, field: str, code: str, message: str) -> None:
        self.issues.append(Issue(code, message, Severity.ERROR, field))

    def warn(self, field: str, code: str, message: str) -> None:
        self.issues.append(Issue(code, message, Severity.WARNING, field))

    def text(self, field: str, *, required: bool = False, max_length: int = 255) -> str | None:
        value = self._cell(field)
        if not value:
            if required:
                self.error(field, "missing_value", f"{self._label(field)} is missing.")
            return None
        if len(value) > max_length:
            self.error(field, "too_long", f"{self._label(field)} is over {max_length} characters.")
            return None
        return value

    def date(self, field: str, *, required: bool = False) -> date | None:
        value = self._cell(field)
        if not value:
            if required:
                self.error(field, "missing_value", f"{self._label(field)} is missing.")
            return None
        parsed = parse_date(value, self._date_format)
        if parsed is None:
            self.error(
                field,
                "invalid_date",
                f"{self._label(field)} {value!r} isn't a valid {self._date_format} date.",
            )
        return parsed

    def whole_number(self, field: str, *, maximum: int) -> int | None:
        value = self._cell(field)
        if not value:
            return None
        if re.fullmatch(r"[0-9]{1,6}", value) is None or int(value) > maximum:
            self.error(
                field,
                "invalid_number",
                f"{self._label(field)} {value!r} must be a whole number up to {maximum}.",
            )
            return None
        return int(value)

    def currency(self, default: str) -> str | None:
        value = self._cell("currency").upper()
        if not value:
            if self._mapping.get("currency"):
                self.issues.append(
                    Issue(
                        "currency_assumed",
                        f"Currency is blank, so the organization's currency ({default}) applies.",
                        Severity.WARNING,
                        "currency",
                    )
                )
            return default
        if value not in CURRENCY_EXPONENTS:
            supported = ", ".join(sorted(CURRENCY_EXPONENTS))
            self.error(
                "currency",
                "unsupported_currency",
                f"Currency {value!r} isn't supported. Use one of {supported}.",
            )
            return None
        return value

    def amount(
        self, field: str, currency: str | None, *, required: bool = False, signed: bool = False
    ) -> int | None:
        """Exact minor units. Only a balance may be zero or below (`signed`)."""
        value = self._cell(field)
        label = self._label(field)
        if not value:
            if required:
                self.error(
                    field,
                    "missing_value",
                    f"{label} is missing. A blank amount is never treated as zero.",
                )
            return None
        if currency is None:
            return None  # The currency's own error explains why the amount can't be read.
        try:
            minor = parse_amount(value, currency)
        except AmountError as error:
            self.error(field, error.code, f"{label}: {error.message}")
            return None
        if minor <= 0 and not signed:
            self.error(field, "not_positive", f"{label} must be greater than zero, not {value!r}.")
            return None
        return minor
