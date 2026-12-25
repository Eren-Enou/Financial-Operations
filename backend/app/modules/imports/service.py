"""The import workflow: upload and preview, then commit or discard."""

import hashlib
from collections import Counter
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer
from sqlalchemy.orm.exc import StaleDataError

from app.config import Settings
from app.db import utc_now
from app.errors import ConflictError, DomainError, NotFoundError
from app.modules.audit import service as audit
from app.modules.exceptions.service import run_detection
from app.modules.identity.context import Context
from app.modules.identity.models import Organization
from app.modules.imports.csv_reader import CsvFile, read_csv
from app.modules.imports.models import ImportBatch, SourceRecord
from app.modules.imports.planner import PLANNERS, PlannedRow, Planner
from app.modules.imports.templates import TEMPLATES, suggest_mapping
from app.modules.imports.types import (
    BatchStatus,
    DateFormat,
    Issue,
    RecordType,
    RowStatus,
    Severity,
)


def find_batch(session: Session, batch_id: int, *, with_content: bool = False) -> ImportBatch:
    query = select(ImportBatch).where(ImportBatch.id == batch_id)
    if with_content:
        query = query.options(undefer(ImportBatch.content))
    batch = session.scalars(query).one_or_none()
    if batch is None:
        raise NotFoundError("That import")
    return batch


def committed_twin(session: Session, batch: ImportBatch) -> ImportBatch | None:
    """The committed import of this very file, if there is one."""
    return session.scalars(
        select(ImportBatch).where(
            ImportBatch.record_type == batch.record_type,
            ImportBatch.file_sha256 == batch.file_sha256,
            ImportBatch.status == BatchStatus.COMMITTED,
            ImportBatch.id != (batch.id or 0),
        )
    ).first()


def _source_records(session: Session, batch: ImportBatch) -> dict[int, SourceRecord]:
    rows = session.scalars(select(SourceRecord).where(SourceRecord.batch_id == batch.id))
    return {row.row_number: row for row in rows}


def _plan(
    session: Session, org: Organization, batch: ImportBatch, csv_file: CsvFile
) -> tuple[Planner, list[PlannedRow]]:
    planner = PLANNERS[RecordType(batch.record_type)](
        session, org, batch.mapping, DateFormat(batch.date_format)
    )
    return planner, planner.plan(csv_file.headers, csv_file.rows)


def _notices(
    session: Session, org: Organization, batch: ImportBatch, csv_file: CsvFile
) -> list[Issue]:
    notices = list(csv_file.notices)
    template = TEMPLATES[RecordType(batch.record_type)]
    twin = committed_twin(session, batch)
    if twin is not None:
        notices.append(
            Issue(
                "duplicate_import",
                f"This exact file was already imported as import {twin.id} ({twin.filename}). "
                "It can't be imported again.",
            )
        )
    missing = [c.label for c in template.columns if c.required and not batch.mapping.get(c.name)]
    if missing:
        notices.append(Issue("column_not_mapped", f"Choose a column for: {', '.join(missing)}."))
    if any(c.name == "currency" for c in template.columns) and not batch.mapping.get("currency"):
        notices.append(
            Issue(
                "currency_assumed",
                "The file has no currency column, so every amount is read as the "
                f"organization's currency ({org.base_currency}).",
                Severity.WARNING,
            )
        )
    used = {header for header in batch.mapping.values() if header}
    unused = [header for header in csv_file.headers if header not in used]
    if unused:
        notices.append(
            Issue(
                "unused_columns",
                f"Not used, but kept with the source rows: {', '.join(unused)}.",
                Severity.INFO,
            )
        )
    return notices


def _store_plan(session: Session, batch: ImportBatch, rows: list[PlannedRow]) -> None:
    existing = _source_records(session, batch)
    for row in rows:
        source = existing.get(row.number)
        if source is None:
            source = SourceRecord(batch_id=batch.id, row_number=row.number, raw=row.raw)
            session.add(source)
        source.status = row.status
        source.issues = [issue.as_dict() for issue in row.issues]
        source.entity_type, source.entity_id = row.entity_type, row.entity_id
    counts = Counter(row.status for row in rows)
    batch.total_rows = len(rows)
    batch.accepted_rows = counts[RowStatus.ACCEPTED]
    batch.rejected_rows = counts[RowStatus.REJECTED]
    batch.conflict_rows = counts[RowStatus.CONFLICT]
    batch.already_imported_rows = counts[RowStatus.ALREADY_IMPORTED]
    batch.warning_rows = sum(
        row.status is RowStatus.ACCEPTED
        and any(issue.severity is Severity.WARNING for issue in row.issues)
        for row in rows
    )


def _refresh_preview(ctx: Context, batch: ImportBatch, csv_file: CsvFile) -> None:
    _, rows = _plan(ctx.session, ctx.org, batch, csv_file)
    batch.notices = [notice.as_dict() for notice in _notices(ctx.session, ctx.org, batch, csv_file)]
    _store_plan(ctx.session, batch, rows)


def create_preview(
    ctx: Context,
    settings: Settings,
    *,
    filename: str,
    content: bytes,
    record_type: RecordType,
    date_format: DateFormat,
) -> ImportBatch:
    if len(content) > settings.max_upload_bytes:
        limit = settings.max_upload_bytes / 1_000_000
        raise DomainError("file_too_large", f"The file is over the {limit:g} MB limit.")
    csv_file = read_csv(content, max_rows=settings.max_import_rows)
    batch = ImportBatch(
        record_type=record_type,
        filename=filename[-255:],
        file_sha256=hashlib.sha256(content).hexdigest(),
        file_size=len(content),
        content=content,
        encoding=csv_file.encoding,
        date_format=date_format,
        headers=csv_file.headers,
        mapping=suggest_mapping(record_type, csv_file.headers),
        status=BatchStatus.PREVIEWED,
        created_by_id=ctx.user.id,
    )
    ctx.session.add(batch)
    ctx.session.flush()
    _refresh_preview(ctx, batch, csv_file)
    ctx.session.commit()
    return batch


def _open_preview(ctx: Context, batch_id: int) -> ImportBatch:
    batch = find_batch(ctx.session, batch_id, with_content=True)
    if batch.status != BatchStatus.PREVIEWED:
        raise ConflictError("not_a_preview", f"This import is already {batch.status}.")
    return batch


def change_mapping(
    ctx: Context,
    settings: Settings,
    batch_id: int,
    mapping: dict[str, str | None],
    date_format: DateFormat,
) -> ImportBatch:
    batch = _open_preview(ctx, batch_id)
    names = {column.name for column in TEMPLATES[RecordType(batch.record_type)].columns}
    if unknown := sorted(mapping.keys() - names):
        raise DomainError("unknown_field", f"Unknown field: {', '.join(unknown)}.")
    if absent := sorted({h for h in mapping.values() if h} - set(batch.headers)):
        raise DomainError("unknown_column", f"The file has no column: {', '.join(absent)}.")
    batch.mapping = {name: mapping.get(name) or None for name in names}
    batch.date_format = date_format
    csv_file = read_csv(batch.content, max_rows=settings.max_import_rows)
    _refresh_preview(ctx, batch, csv_file)
    ctx.session.commit()
    return batch


def commit(ctx: Context, settings: Settings, batch_id: int, *, as_of: date) -> ImportBatch:
    """Import the accepted rows in one transaction: all of them, or none."""
    session = ctx.session
    batch = _open_preview(ctx, batch_id)
    csv_file = read_csv(batch.content, max_rows=settings.max_import_rows)
    twin = committed_twin(session, batch)
    if twin is not None:
        raise ConflictError(
            "duplicate_import",
            f"This exact file was already imported as import {twin.id} ({twin.filename}).",
        )
    try:
        # Claim the batch first. This takes the write lock, and the version check on the row
        # stops a second commit of the same preview.
        batch.status = BatchStatus.COMMITTED
        batch.committed_by_id = ctx.user.id
        batch.committed_at = utc_now()
        session.flush()
        # One import at a time per organization. SQLite has one writer and ignores this.
        session.execute(
            select(Organization.id).where(Organization.id == ctx.org.id).with_for_update()
        )

        planner, rows = _plan(session, ctx.org, batch, csv_file)
        sources = _source_records(session, batch)
        if any(sources[row.number].status != row.status for row in rows):
            session.rollback()
            batch = _open_preview(ctx, batch_id)
            _refresh_preview(ctx, batch, csv_file)
            session.commit()
            raise ConflictError(
                "preview_outdated",
                "Records changed after this preview was made, so nothing was imported. "
                "Review the updated preview.",
            )
        if not any(row.status is RowStatus.ACCEPTED for row in rows):
            raise DomainError("nothing_to_import", "No row in this file can be imported.")

        facts = planner.apply(sources)
        _store_plan(session, batch, rows)
        session.flush()
        audit.record(
            session,
            actor_id=ctx.user.id,
            action="import.committed",
            entity_type="import_batch",
            entity_id=batch.id,
            summary=(
                f"Imported {batch.accepted_rows} of {batch.total_rows} rows of "
                f"{batch.record_type} from {batch.filename}"
            ),
            details={
                "accepted": batch.accepted_rows,
                "rejected": batch.rejected_rows,
                "conflict": batch.conflict_rows,
                "already_imported": batch.already_imported_rows,
                **facts,
            },
        )
        run_detection(session, as_of=as_of, actor_id=None)
        session.commit()
    except (StaleDataError, IntegrityError):
        session.rollback()
        raise ConflictError(
            "import_conflict",
            "Another import changed the same records at the same time. Nothing was imported. "
            "Try again.",
        ) from None
    except Exception:
        session.rollback()
        raise
    return batch


def discard(ctx: Context, batch_id: int) -> ImportBatch:
    batch = _open_preview(ctx, batch_id)
    batch.status = BatchStatus.DISCARDED
    audit.record(
        ctx.session,
        actor_id=ctx.user.id,
        action="import.discarded",
        entity_type="import_batch",
        entity_id=batch.id,
        summary=f"Discarded the preview of {batch.filename}",
    )
    ctx.session.commit()
    return batch
