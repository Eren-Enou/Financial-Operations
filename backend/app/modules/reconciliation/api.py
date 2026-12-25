import json
from collections import defaultdict
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.errors import DomainError
from app.modules.exceptions.changes import records_version
from app.modules.identity.context import Context, ContextDep
from app.modules.identity.service import member_names
from app.modules.imports.api import IssueOut, TemplateColumnOut
from app.modules.imports.types import DateFormat
from app.modules.receivables.ledger import Bucket
from app.modules.receivables.loading import load_ledger
from app.modules.reconciliation import service
from app.modules.reconciliation.models import (
    BalanceReport,
    BalanceReportRow,
    Reconciliation,
    ReconciliationLine,
)
from app.modules.reconciliation.report import AGING_TEMPLATE, AgedBy, Basis, ReportRowStatus
from app.modules.reconciliation.service import LineStatus
from app.modules.records.models import Credit, Invoice, Payment
from app.modules.records.service import require
from app.money import to_text

router = APIRouter(prefix="/reconciliation", tags=["Reconciliation"])

Amount = Annotated[str, Field(description="Exact decimal text in the report's currency.")]


class GroupOut(BaseModel):
    status: LineStatus
    customers: int
    report: Amount | None  # Null when the group has no figure on that side.
    calculated: Amount | None
    difference: Amount


class ReconciliationSummaryOut(BaseModel):
    id: int
    created_at: datetime
    created_by: str | None
    report_total: Amount
    calculated_total: Amount
    difference: Amount  # Report minus calculated.
    matched: int
    to_review: int
    # False when some customers or rows couldn't be compared, so the totals don't cover them.
    is_complete: bool
    # Whether records were imported or corrected after this comparison.
    records_changed_since: bool


class ReportOut(BaseModel):
    id: int
    filename: str
    file_sha256: str
    as_of: date
    currency: str
    basis: Basis
    aged_by: AgedBy
    stated_total: Amount | None
    notices: list[IssueOut]
    total_rows: int
    rows_without_customer: int
    created_by: str | None
    created_at: datetime
    comparisons: list[ReconciliationSummaryOut]  # Newest first.


class LineOut(BaseModel):
    id: int
    status: LineStatus
    customer_id: int | None
    customer_code: str
    customer_name: str | None
    report: Amount | None  # Null means no figure. It never stands for zero.
    calculated: Amount | None
    difference: Amount | None
    report_row_id: int | None
    hint: str | None


class ReconciliationOut(ReconciliationSummaryOut):
    report: ReportOut
    groups: list[GroupOut]
    zero_not_listed: int
    lines: list[LineOut]


class ReportRowOut(BaseModel):
    id: int
    row_number: int
    raw: dict[str, str]
    status: ReportRowStatus
    issues: list[IssueOut]
    customer_code: str | None
    balance: Amount | None


class HintOut(BaseModel):
    code: str
    text: str


class EvidenceRecordOut(BaseModel):
    """A record that the calculated balance was made of, as it was at that moment."""

    type: str
    id: int
    label: str
    dated_on: date
    due_on: date | None
    amount: Amount
    # What it added to the balance. Unapplied money counts below zero.
    open_amount: Amount
    version: int
    corrected_since: bool


class BucketPairOut(BaseModel):
    bucket: Bucket
    report: Amount | None
    calculated: Amount | None


class LineDetailOut(LineOut):
    reconciliation_id: int
    as_of: date
    currency: str
    basis: Basis
    hints: list[HintOut]
    parts: dict[str, Amount]  # Outstanding, unapplied and so on. Empty without records.
    records: list[EvidenceRecordOut]
    buckets: list[BucketPairOut]
    buckets_comparable: bool
    report_rows: list[ReportRowOut]
    # The balance for the same date from the records as they are now.
    calculated_now: Amount | None


class ReportFormatOut(BaseModel):
    columns: list[TemplateColumnOut]


def _summary(ctx: Context, item: Reconciliation, report: ReportOut) -> ReconciliationSummaryOut:
    counts = {group["status"]: group["customers"] for group in item.groups}
    matched = counts.get(LineStatus.MATCHED, 0)
    not_compared = sum(
        counts.get(status, 0)
        for status in (LineStatus.DUPLICATE_IN_REPORT, LineStatus.UNREADABLE_IN_REPORT)
    )
    return ReconciliationSummaryOut(
        id=item.id,
        created_at=item.created_at,
        created_by=member_names(ctx.session).get(item.created_by_id),
        report_total=to_text(item.report_total_minor, report.currency),
        calculated_total=to_text(item.calculated_total_minor, report.currency),
        difference=to_text(item.report_total_minor - item.calculated_total_minor, report.currency),
        matched=matched,
        to_review=sum(counts.values()) - matched,
        is_complete=not_compared == 0 and report.rows_without_customer == 0,
        records_changed_since=records_version(ctx.session) > item.records_version,
    )


def _reports_out(ctx: Context, reports: list[BalanceReport]) -> list[ReportOut]:
    names = member_names(ctx.session)
    ids = [report.id for report in reports]
    rows: dict[int, int] = {}
    unplaced: dict[int, int] = {}
    for report_id, total, coded in ctx.session.execute(
        select(
            BalanceReportRow.report_id,
            func.count(BalanceReportRow.id),
            func.count(BalanceReportRow.customer_code),
        )
        .where(
            BalanceReportRow.report_id.in_(ids),
            BalanceReportRow.status != ReportRowStatus.REPORT_TOTAL,
        )
        .group_by(BalanceReportRow.report_id)
    ):
        rows[report_id], unplaced[report_id] = total, total - coded
    comparisons: dict[int, list[Reconciliation]] = defaultdict(list)
    for item in ctx.session.scalars(
        select(Reconciliation)
        .where(Reconciliation.report_id.in_(ids))
        .order_by(Reconciliation.id.desc())
    ):
        comparisons[item.report_id].append(item)
    out = []
    for report in reports:
        entry = ReportOut(
            id=report.id,
            filename=report.filename,
            file_sha256=report.file_sha256,
            as_of=report.as_of,
            currency=report.currency,
            basis=Basis(report.basis),
            aged_by=AgedBy(report.aged_by),
            stated_total=(
                None
                if report.stated_total_minor is None
                else to_text(report.stated_total_minor, report.currency)
            ),
            notices=[IssueOut(**notice) for notice in report.notices],
            total_rows=rows.get(report.id, 0),
            rows_without_customer=unplaced.get(report.id, 0),
            created_by=names.get(report.created_by_id),
            created_at=report.created_at,
            comparisons=[],
        )
        entry.comparisons = [_summary(ctx, item, entry) for item in comparisons[report.id]]
        out.append(entry)
    return out


def _text(minor: int | None, currency: str) -> str | None:
    return None if minor is None else to_text(minor, currency)


def _line_out(line: ReconciliationLine, currency: str) -> LineOut:
    hints = line.evidence["hints"]
    return LineOut(
        id=line.id,
        status=LineStatus(line.status),
        customer_id=line.customer_id,
        customer_code=line.customer_code,
        customer_name=line.customer_name,
        report=_text(line.report_minor, currency),
        calculated=_text(line.calculated_minor, currency),
        difference=_text(line.difference_minor, currency),
        report_row_id=line.report_row_id,
        hint=hints[0]["text"] if hints else None,
    )


def _reconciliation_out(ctx: Context, item: Reconciliation) -> ReconciliationOut:
    report = _reports_out(ctx, [service.find_report(ctx.session, item.report_id)])[0]
    lines = ctx.session.scalars(
        select(ReconciliationLine)
        .where(ReconciliationLine.reconciliation_id == item.id)
        .order_by(ReconciliationLine.customer_name, ReconciliationLine.id)
    )
    summary = next(c for c in report.comparisons if c.id == item.id)
    return ReconciliationOut(
        **summary.model_dump(),
        report=report,
        groups=[
            GroupOut(
                status=LineStatus(group["status"]),
                customers=group["customers"],
                report=_text(group["report_minor"], report.currency),
                calculated=_text(group["calculated_minor"], report.currency),
                difference=to_text(group["difference_minor"], report.currency),
            )
            for group in item.groups
        ],
        zero_not_listed=item.zero_not_listed,
        lines=[_line_out(line, report.currency) for line in lines],
    )


def _row_out(row: BalanceReportRow, currency: str) -> ReportRowOut:
    return ReportRowOut(
        id=row.id,
        row_number=row.row_number,
        raw=row.raw,
        status=ReportRowStatus(row.status),
        issues=[IssueOut(**issue) for issue in row.issues],
        customer_code=row.customer_code,
        balance=_text(row.balance_minor, currency),
    )


@router.get("/format")
def report_format() -> ReportFormatOut:
    """The columns of an aging report file."""
    return ReportFormatOut(
        columns=[
            TemplateColumnOut(
                name=c.name, label=c.label, required=c.required, description=c.description
            )
            for c in AGING_TEMPLATE.columns
        ]
    )


@router.get("/reports")
def list_reports(ctx: ContextDep) -> list[ReportOut]:
    reports = ctx.session.scalars(
        select(BalanceReport).order_by(BalanceReport.id.desc()).limit(100)
    )
    return _reports_out(ctx, list(reports))


@router.post("/reports", status_code=201)
def upload_report(
    ctx: ContextDep,
    request: Request,
    file: Annotated[UploadFile, File()],
    as_of: Annotated[date, Form(description="The report's own reporting date.")],
    currency: Annotated[str, Form(min_length=3, max_length=3)],
    basis: Annotated[Basis, Form(description="What a customer's balance in the report means.")],
    aged_by: Annotated[AgedBy, Form()] = AgedBy.UNKNOWN,
    date_format: Annotated[DateFormat, Form()] = DateFormat.ISO,
    mapping: Annotated[str | None, Form(description="JSON: field to column name.")] = None,
) -> ReconciliationOut:
    """Upload a customer aging summary and compare it with the calculated balances.

    The report is kept as evidence. It never becomes an accounting record.
    """
    settings = request.app.state.settings
    item = service.import_report(
        ctx,
        settings,
        service.ReportRequest(
            filename=file.filename or "report.csv",
            content=file.file.read(settings.max_upload_bytes + 1),
            as_of=as_of,
            currency=currency.upper(),
            basis=basis,
            aged_by=aged_by,
            date_format=date_format,
            mapping=_parse_mapping(mapping),
        ),
    )
    ctx.session.commit()
    return _reconciliation_out(ctx, item)


def _parse_mapping(text: str | None) -> dict[str, str | None] | None:
    if text is None:
        return None
    try:
        mapping: Any = json.loads(text)
    except ValueError:
        mapping = None
    if not isinstance(mapping, dict) or not all(
        value is None or isinstance(value, str) for value in mapping.values()
    ):
        raise DomainError("invalid_mapping", "The column choices can't be read.")
    return mapping


@router.get("/reports/{report_id}/rows")
def list_report_rows(
    ctx: ContextDep,
    report_id: int,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ReportRowOut]:
    """The report's rows, exactly as they were uploaded."""
    report = service.find_report(ctx.session, report_id)
    rows = ctx.session.scalars(
        select(BalanceReportRow)
        .where(BalanceReportRow.report_id == report.id)
        .order_by(BalanceReportRow.row_number)
        .limit(limit)
        .offset(offset)
    )
    return [_row_out(row, report.currency) for row in rows]


@router.post("/reports/{report_id}/comparisons", status_code=201)
def compare_again(ctx: ContextDep, report_id: int) -> ReconciliationOut:
    """Compare a report with the records as they are now. Earlier comparisons stay as they are."""
    item = service.compare(ctx, service.find_report(ctx.session, report_id))
    ctx.session.commit()
    return _reconciliation_out(ctx, item)


@router.get("/comparisons/{comparison_id}")
def get_comparison(ctx: ContextDep, comparison_id: int) -> ReconciliationOut:
    return _reconciliation_out(ctx, service.find_reconciliation(ctx.session, comparison_id))


@router.get("/comparisons/{comparison_id}/lines/{line_id}")
def get_line(ctx: ContextDep, comparison_id: int, line_id: int) -> LineDetailOut:
    """One customer: both balances, the records behind them, and what might explain them."""
    item = service.find_reconciliation(ctx.session, comparison_id)
    line = require(ctx.session, ReconciliationLine, line_id, "That comparison line")
    if line.reconciliation_id != item.id:
        raise DomainError("wrong_comparison", "That line belongs to another comparison.")
    report = service.find_report(ctx.session, item.report_id)
    currency, basis, evidence = report.currency, Basis(report.basis), line.evidence

    records = evidence.get("records", [])
    versions: dict[tuple[str, int], int] = {}
    for kind, model in (("invoice", Invoice), ("payment", Payment), ("credit", Credit)):
        ids = [r["id"] for r in records if r["type"] == kind]
        if ids:
            for record_id, version in ctx.session.execute(
                select(model.id, model.version).where(model.id.in_(ids))
            ):
                versions[(kind, record_id)] = version

    now = None
    if line.customer_id is not None:
        totals = load_ledger(ctx.session, report.as_of).by_customer.get(line.customer_id, {})
        if currency in totals:
            now = to_text(service.balance(totals[currency], basis), currency)

    reported = evidence.get("report_buckets") or {}
    calculated = evidence.get("calculated_buckets") or {}
    rows = ctx.session.scalars(
        select(BalanceReportRow)
        .where(
            BalanceReportRow.report_id == report.id,
            BalanceReportRow.customer_code == line.customer_code,
        )
        .order_by(BalanceReportRow.row_number)
    )
    return LineDetailOut(
        **_line_out(line, currency).model_dump(),
        reconciliation_id=item.id,
        as_of=report.as_of,
        currency=currency,
        basis=basis,
        hints=[HintOut(**hint) for hint in evidence["hints"]],
        parts={k: to_text(v, currency) for k, v in evidence.get("calculated", {}).items()},
        records=[
            EvidenceRecordOut(
                type=r["type"],
                id=r["id"],
                label=r["label"],
                dated_on=r["dated_on"],
                due_on=r["due_on"],
                amount=to_text(r["amount_minor"], currency),
                open_amount=to_text(r["open_minor"], currency),
                version=r["version"],
                corrected_since=versions[(r["type"], r["id"])] > r["version"],
            )
            for r in records
        ],
        buckets=[
            BucketPairOut(
                bucket=bucket,
                report=_text(reported.get(bucket), currency),
                calculated=_text(calculated.get(bucket), currency),
            )
            for bucket in Bucket
            if bucket in reported or calculated.get(bucket)
        ],
        buckets_comparable=basis is Basis.OPEN_INVOICES and report.aged_by == AgedBy.DUE_DATE,
        report_rows=[_row_out(row, currency) for row in rows],
        calculated_now=now,
    )
