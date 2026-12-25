from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select

from app.config import REPO_DIR
from app.errors import NotFoundError
from app.modules.identity.context import Context, ContextDep
from app.modules.identity.service import member_names
from app.modules.imports import service
from app.modules.imports.models import ImportBatch, SourceRecord
from app.modules.imports.templates import TEMPLATES
from app.modules.imports.types import BatchStatus, DateFormat, RecordType, RowStatus, Severity
from app.modules.receivables.ledger import Totals
from app.modules.records.api import ChangeOut
from app.modules.records.service import RecordRef, customer_names, record_refs
from app.money import to_text

router = APIRouter(tags=["Imports"])

Amount = Annotated[str, Field(description="Exact decimal text in the stated currency.")]


class IssueOut(BaseModel):
    code: str
    message: str
    severity: Severity
    field: str | None = None


class TemplateColumnOut(BaseModel):
    name: str
    label: str
    required: bool
    description: str


class TemplateOut(BaseModel):
    record_type: RecordType
    label: str
    description: str
    columns: list[TemplateColumnOut]


class ImportOut(BaseModel):
    id: int
    record_type: RecordType
    filename: str
    file_sha256: str
    file_size: int
    encoding: str
    date_format: DateFormat
    headers: list[str]
    mapping: dict[str, str | None]
    notices: list[IssueOut]
    status: BatchStatus
    is_duplicate: bool
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    conflict_rows: int
    already_imported_rows: int
    warning_rows: int
    corrected_rows: int
    created_by: str | None
    created_at: datetime
    committed_by: str | None
    committed_at: datetime | None


class SourceRecordOut(BaseModel):
    id: int
    batch_id: int
    row_number: int
    raw: dict[str, str]
    status: RowStatus
    issues: list[IssueOut]
    entity_type: str | None
    entity_id: int | None


class ImportRowsOut(BaseModel):
    total: int
    rows: list[SourceRecordOut]


class SourceRecordDetailOut(SourceRecordOut):
    filename: str
    record_type: RecordType
    imported_at: datetime | None


class ProposalOut(BaseModel):
    """A stored record that the file states differently, and how."""

    key: str
    digest: str  # Send it back to accept exactly this change.
    record: RecordRef
    customer_name: str
    from_version: int
    changes: list[ChangeOut]
    cautions: list[str]
    row_numbers: list[int]
    # Balances for this date and later can change. Null when no balance does.
    affects_from: date | None


class BalanceOut(BaseModel):
    outstanding: Amount
    overdue: Amount
    unapplied: Amount
    over_applied: Amount
    net: Amount


class EffectOut(BaseModel):
    customer_id: int
    customer_name: str
    currency: str
    before: BalanceOut | None  # Null when the customer has no records.
    after: BalanceOut | None


class CorrectionPreviewOut(BaseModel):
    as_of: date
    effects: list[EffectOut]
    # References that named an invoice in vain, and find it because of the corrections.
    references_matched: int


class CorrectionKeysIn(BaseModel):
    keys: Annotated[list[str], Field(min_length=1)]


class AcceptedIn(BaseModel):
    key: str
    digest: str


Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]


class AcceptIn(BaseModel):
    corrections: Annotated[list[AcceptedIn], Field(min_length=1)]
    reason: Reason

    def acceptance(self) -> service.Acceptance:
        return service.Acceptance({c.key: c.digest for c in self.corrections}, self.reason)


class MappingIn(BaseModel):
    mapping: dict[str, str | None]
    date_format: DateFormat


def batches_out(ctx: Context, batches: list[ImportBatch]) -> list[ImportOut]:
    names = member_names(ctx.session)
    return [
        ImportOut(
            **{
                name: getattr(batch, name)
                for name in ImportOut.model_fields
                if name not in ("notices", "is_duplicate", "created_by", "committed_by")
            },
            notices=[IssueOut(**notice) for notice in batch.notices],
            is_duplicate=batch.status != BatchStatus.COMMITTED
            and any(notice["code"] == "duplicate_import" for notice in batch.notices),
            created_by=names.get(batch.created_by_id),
            committed_by=names.get(batch.committed_by_id) if batch.committed_by_id else None,
        )
        for batch in batches
    ]


def _row_out(row: SourceRecord) -> dict[str, Any]:
    return {name: getattr(row, name) for name in SourceRecordOut.model_fields}


@router.get("/import-templates")
def list_templates() -> list[TemplateOut]:
    """The fields of each supported CSV file."""
    return [
        TemplateOut(
            record_type=RecordType(template.record_type),
            label=template.label,
            description=template.description,
            columns=[
                TemplateColumnOut(
                    name=c.name, label=c.label, required=c.required, description=c.description
                )
                for c in template.columns
            ],
        )
        for template in TEMPLATES.values()
    ]


@router.get("/import-templates/{record_type}/example.csv", response_class=Response)
def download_example(record_type: RecordType) -> Response:
    """An example file with synthetic data."""
    path = REPO_DIR / "samples" / f"{record_type}.csv"
    if not path.is_file():
        raise NotFoundError("That example file")
    return Response(
        path.read_bytes(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{record_type}-example.csv"'},
    )


@router.post("/imports", status_code=201)
def upload(
    ctx: ContextDep,
    request: Request,
    file: Annotated[UploadFile, File()],
    record_type: Annotated[RecordType, Form()],
    date_format: Annotated[DateFormat, Form()] = DateFormat.ISO,
) -> ImportOut:
    """Upload a CSV file and get a preview. Nothing is imported until the preview is committed."""
    settings = request.app.state.settings
    batch = service.create_preview(
        ctx,
        settings,
        filename=file.filename or "upload.csv",
        content=file.file.read(settings.max_upload_bytes + 1),
        record_type=record_type,
        date_format=date_format,
    )
    return batches_out(ctx, [batch])[0]


@router.get("/imports")
def list_imports(ctx: ContextDep) -> list[ImportOut]:
    batches = ctx.session.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(200))
    return batches_out(ctx, list(batches))


@router.get("/imports/{batch_id}")
def get_import(ctx: ContextDep, batch_id: int) -> ImportOut:
    return batches_out(ctx, [service.find_batch(ctx.session, batch_id)])[0]


@router.get("/imports/{batch_id}/rows")
def list_import_rows(
    ctx: ContextDep,
    batch_id: int,
    status: RowStatus | None = None,
    with_issues: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ImportRowsOut:
    service.find_batch(ctx.session, batch_id)
    query = select(SourceRecord).where(SourceRecord.batch_id == batch_id)
    if status is not None:
        query = query.where(SourceRecord.status == status)
    rows = list(ctx.session.scalars(query.order_by(SourceRecord.row_number)))
    if with_issues:
        rows = [row for row in rows if row.issues]
    return ImportRowsOut(
        total=len(rows),
        rows=[SourceRecordOut(**_row_out(row)) for row in rows[offset : offset + limit]],
    )


@router.put("/imports/{batch_id}/mapping")
def change_mapping(ctx: ContextDep, request: Request, batch_id: int, body: MappingIn) -> ImportOut:
    """Choose other columns or another date format for a preview."""
    batch = service.change_mapping(
        ctx, request.app.state.settings, batch_id, body.mapping, body.date_format
    )
    return batches_out(ctx, [batch])[0]


@router.post("/imports/{batch_id}/commit")
def commit_import(
    ctx: ContextDep, request: Request, batch_id: int, body: AcceptIn | None = None
) -> ImportOut:
    """Import the new rows, all or none, and check the records as of today.

    Rows that disagree with a stored record change nothing, unless the body names them as
    accepted corrections and gives a reason.
    """
    acceptance = body.acceptance() if body else None
    batch = service.commit(ctx, request.app.state.settings, batch_id, acceptance)
    return batches_out(ctx, [batch])[0]


@router.get("/imports/{batch_id}/corrections")
def list_proposed_corrections(
    ctx: ContextDep, request: Request, batch_id: int
) -> list[ProposalOut]:
    """The corrections that this file proposes to the records as they are now."""
    found = service.proposals(ctx, request.app.state.settings, batch_id)
    names = customer_names(ctx.session)
    refs = record_refs(ctx.session, ((p.entity_type, p.entity_id) for p in found))
    return [
        ProposalOut(
            key=p.key,
            digest=p.digest,
            record=refs[(p.entity_type, p.entity_id)],
            customer_name=names[p.customer_id],
            from_version=p.from_version,
            changes=[ChangeOut(label=c.label, before=c.before, after=c.after) for c in p.changes],
            cautions=p.cautions,
            row_numbers=[row.number for row in p.rows],
            affects_from=p.affects_from,
        )
        for p in found
    ]


@router.post("/imports/{batch_id}/corrections/preview")
def preview_corrections(
    ctx: ContextDep, request: Request, batch_id: int, body: CorrectionKeysIn
) -> CorrectionPreviewOut:
    """What the chosen corrections would do to balances as of today. Changes nothing."""

    def balance(totals: Totals | None) -> BalanceOut | None:
        if totals is None:
            return None
        return BalanceOut(
            outstanding=to_text(totals.outstanding, totals.currency),
            overdue=to_text(totals.overdue, totals.currency),
            unapplied=to_text(
                totals.unapplied_payments + totals.unapplied_credits, totals.currency
            ),
            over_applied=to_text(totals.over_applied, totals.currency),
            net=to_text(totals.net, totals.currency),
        )

    effects, matched = service.preview_effect(ctx, request.app.state.settings, batch_id, body.keys)
    names = customer_names(ctx.session)
    return CorrectionPreviewOut(
        as_of=ctx.today,
        effects=[
            EffectOut(
                customer_id=e.customer_id,
                customer_name=names[e.customer_id],
                currency=e.currency,
                before=balance(e.before),
                after=balance(e.after),
            )
            for e in effects
        ],
        references_matched=matched,
    )


@router.post("/imports/{batch_id}/corrections")
def accept_corrections(
    ctx: ContextDep, request: Request, batch_id: int, body: AcceptIn
) -> ImportOut:
    """Accept corrections that were left alone when this file was imported."""
    batch = service.accept_corrections(ctx, request.app.state.settings, batch_id, body.acceptance())
    return batches_out(ctx, [batch])[0]


@router.post("/imports/{batch_id}/discard")
def discard_import(ctx: ContextDep, batch_id: int) -> ImportOut:
    return batches_out(ctx, [service.discard(ctx, batch_id)])[0]


@router.get("/source-records/{source_record_id}")
def get_source_record(ctx: ContextDep, source_record_id: int) -> SourceRecordDetailOut:
    """The original row behind an accounting record, exactly as it was uploaded."""
    row = ctx.session.execute(
        select(SourceRecord, ImportBatch)
        .join(ImportBatch, ImportBatch.id == SourceRecord.batch_id)
        .where(SourceRecord.id == source_record_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("That source record")
    source, batch = row
    return SourceRecordDetailOut(
        **_row_out(source),
        filename=batch.filename,
        record_type=RecordType(batch.record_type),
        imported_at=batch.committed_at,
    )


def count_previews(ctx: Context) -> int:
    return (
        ctx.session.scalar(
            select(func.count(ImportBatch.id)).where(ImportBatch.status == BatchStatus.PREVIEWED)
        )
        or 0
    )
