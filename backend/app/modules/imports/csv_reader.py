"""Turns uploaded bytes into rows of text. Knows CSV, and nothing about accounting."""

import csv
import io
from dataclasses import dataclass, field

from app.errors import DomainError
from app.modules.imports.types import Issue, Severity


class CsvFileError(DomainError):
    status_code = 422


@dataclass(frozen=True, slots=True)
class CsvRow:
    number: int  # As a spreadsheet shows it: the header is row 1.
    cells: list[str]


@dataclass(frozen=True, slots=True)
class CsvFile:
    headers: list[str]
    rows: list[CsvRow]
    encoding: str
    notices: list[Issue] = field(default_factory=list)


def _decode(content: bytes) -> tuple[str, str, list[Issue]]:
    if content.startswith(b"PK\x03\x04") or content.startswith(b"\xd0\xcf\x11\xe0"):
        raise CsvFileError(
            "not_csv", "This looks like an Excel workbook. Save it as CSV and upload that file."
        )
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return content.decode("utf-16"), "utf-16", []
        except UnicodeDecodeError:
            raise CsvFileError("bad_encoding", "The file isn't readable text.") from None
    if b"\x00" in content:
        raise CsvFileError("not_csv", "This isn't a text file. Upload a CSV file.")
    try:
        return content.decode("utf-8-sig"), "utf-8", []
    except UnicodeDecodeError:
        pass
    try:
        text = content.decode("cp1252")
    except UnicodeDecodeError:
        raise CsvFileError(
            "bad_encoding", "The file isn't readable text. Save it as UTF-8."
        ) from None
    notice = Issue(
        "legacy_encoding",
        "The file isn't UTF-8, so it was read as Windows-1252. Check names with accents.",
        Severity.WARNING,
    )
    return text, "cp1252", [notice]


def read_csv(content: bytes, *, max_rows: int) -> CsvFile:
    if not content.strip():
        raise CsvFileError("empty_file", "The file is empty.")
    text, encoding, notices = _decode(content)

    rows: list[CsvRow] = []
    headers: list[str] = []
    try:
        # newline="" leaves line breaks inside quoted cells alone.
        for number, cells in enumerate(csv.reader(io.StringIO(text, newline=""), strict=True), 1):
            if number == 1:
                headers = [cell.strip() for cell in cells]
                continue
            if not any(cell.strip() for cell in cells):
                continue  # A blank line carries no record.
            if len(rows) >= max_rows:
                raise CsvFileError(
                    "too_many_rows", f"The file has more than {max_rows:,} rows. Split it up."
                )
            rows.append(CsvRow(number, cells))
    except csv.Error as error:
        raise CsvFileError("malformed_csv", f"The file isn't valid CSV: {error}.") from None

    if len([header for header in headers if header]) < 2:
        raise CsvFileError(
            "no_columns",
            "Only one column was found. The first row must hold the column names, "
            "separated by commas.",
        )
    # Trailing empty header cells come from spreadsheets; unnamed ones get a visible name.
    while headers and not headers[-1]:
        headers.pop()
    headers = [header or f"(column {i})" for i, header in enumerate(headers, 1)]
    seen: set[str] = set()
    for header in headers:
        if header.casefold() in seen:
            raise CsvFileError("duplicate_header", f"The column {header!r} appears twice.")
        seen.add(header.casefold())
    if not rows:
        raise CsvFileError("no_rows", "The file has column names but no records.")
    return CsvFile(headers, rows, encoding, notices)
