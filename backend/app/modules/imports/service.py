"""The import workflow: upload and preview, then commit or discard.

A commit imports the new records, and applies the corrections that the person accepted by
name. Corrections that are left alone stay on the import as conflicts and can be accepted
later, from the same file.
"""

import hashlib
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.exc import StaleDataError

from app.config import Settings
from app.db import utc_now
from app.errors import ConflictError, DomainError, NotFoundError
from app.modules.audit import service as audit
from app.modules.exceptions.service import run_detection
from app.modules.identity.context import Context
from app.modules.identity.models import Organization
from app.modules.imports.corrections import Proposal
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
from app.modules.receivables.ledger import Totals
from app.modules.receivables.loading import load_facts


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
        session, org, batch.mapping, DateFormat(batch.date_format), batch.id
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
                "It can't be imported again. If you left corrections in it, open that import to "
                "accept them.",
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
    batch.corrected_rows = counts[RowStatus.CORRECTED]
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
        mapping=suggest_mapping(TEMPLATES[record_type], csv_file.headers),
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


@dataclass(frozen=True, slots=True)
class Acceptance:
    """The corrections that a person accepts: each one's key and the digest they were shown."""

    digests: dict[str, str]
    reason: str


def _chosen(planner: Planner, acceptance: Acceptance | None) -> list[Proposal] | None:
    """The accepted proposals, or None when one isn't what the person saw any more."""
    if acceptance is None:
        return []
    proposals = {key: planner.proposals.get(key) for key in acceptance.digests}
    chosen = [p for key, p in proposals.items() if p and p.digest == acceptance.digests[key]]
    return chosen if len(chosen) == len(proposals) else None


def _same_as_preview(rows: list[PlannedRow], sources: dict[int, SourceRecord]) -> bool:
    """Compares all that the preview showed, so that a changed warning is seen as well."""
    return all(
        (source.status, source.issues, source.entity_type, source.entity_id)
        == (row.status, [i.as_dict() for i in row.issues], row.entity_type, row.entity_id)
        for row in rows
        for source in (sources[row.number],)
    )


_OUTDATED = (
    "Records changed after this preview was made, so nothing was imported. "
    "Review the updated preview."
)


def commit(
    ctx: Context, settings: Settings, batch_id: int, acceptance: Acceptance | None = None
) -> ImportBatch:
    """Import the new rows and apply the accepted corrections in one transaction."""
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
        _lock_organization(ctx)

        planner, rows = _plan(session, ctx.org, batch, csv_file)
        sources = _source_records(session, batch)
        chosen = _chosen(planner, acceptance)
        if chosen is None or not _same_as_preview(rows, sources):
            session.rollback()
            batch = _open_preview(ctx, batch_id)
            _refresh_preview(ctx, batch, csv_file)
            session.commit()
            raise ConflictError("preview_outdated", _OUTDATED)
        if not chosen and not any(row.status is RowStatus.ACCEPTED for row in rows):
            raise DomainError(
                "nothing_to_import",
                "No row in this file adds a record, and no correction was accepted.",
            )

        facts = planner.apply(sources)
        facts |= _correct(ctx, planner, chosen, sources, acceptance)
        _store_plan(session, batch, rows)
        session.flush()
        _record_commit(ctx, batch, facts)
        run_detection(session, as_of=ctx.today, today=ctx.today, actor_id=None, batch_id=batch.id)
        session.commit()
    except (StaleDataError, IntegrityError):
        session.rollback()
        raise _busy() from None
    except Exception:
        session.rollback()
        raise
    return batch


def _busy() -> ConflictError:
    return ConflictError(
        "import_conflict",
        "Another import changed the same records at the same time. Nothing was imported. "
        "Try again.",
    )


def _lock_organization(ctx: Context) -> None:
    """One import at a time per organization. SQLite has one writer and ignores this."""
    ctx.session.execute(
        select(Organization.id).where(Organization.id == ctx.org.id).with_for_update()
    )


def _correct(
    ctx: Context,
    planner: Planner,
    chosen: list[Proposal],
    sources: dict[int, SourceRecord],
    acceptance: Acceptance | None,
) -> dict[str, list[int]]:
    if not chosen or acceptance is None:
        return {}
    applied, linked = planner.correct(
        chosen, sources, actor_id=ctx.user.id, reason=acceptance.reason
    )
    return {
        "corrections": [correction.id for correction in applied],
        "allocations_linked_after_correction": linked,
    }


def _record_commit(ctx: Context, batch: ImportBatch, facts: dict[str, object]) -> None:
    corrected = f" and corrected {batch.corrected_rows}" if batch.corrected_rows else ""
    audit.record(
        ctx.session,
        actor_id=ctx.user.id,
        action="import.committed",
        entity_type="import_batch",
        entity_id=batch.id,
        summary=(
            f"Imported {batch.accepted_rows}{corrected} of {batch.total_rows} rows of "
            f"{batch.record_type} from {batch.filename}"
        ),
        details={
            "accepted": batch.accepted_rows,
            "corrected": batch.corrected_rows,
            "rejected": batch.rejected_rows,
            "conflict": batch.conflict_rows,
            "already_imported": batch.already_imported_rows,
            **facts,
        },
    )


# --- Corrections -----------------------------------------------------------------------------


def _reviewable(ctx: Context, batch_id: int) -> ImportBatch:
    batch = find_batch(ctx.session, batch_id, with_content=True)
    if batch.status == BatchStatus.DISCARDED:
        raise ConflictError("discarded", "This import was discarded.")
    return batch


def proposals(ctx: Context, settings: Settings, batch_id: int) -> list[Proposal]:
    """The corrections that a file proposes against the records as they are now."""
    batch = _reviewable(ctx, batch_id)
    if not batch.conflict_rows:
        return []
    csv_file = read_csv(batch.content, max_rows=settings.max_import_rows)
    planner, _ = _plan(ctx.session, ctx.org, batch, csv_file)
    return list(planner.proposals.values())


@dataclass(frozen=True, slots=True)
class Effect:
    """One customer's balance in one currency, before and after. Null: no records."""

    customer_id: int
    currency: str
    before: Totals | None
    after: Totals | None


def preview_effect(
    ctx: Context, settings: Settings, batch_id: int, keys: list[str]
) -> tuple[list[Effect], int]:
    """What the chosen corrections alone would do to balances as of today.

    Runs the very code that accepting them runs, and rolls it back. So what is shown is what
    will happen. Also returns how many references would find their invoice because of it.
    """
    session = ctx.session
    batch = _reviewable(ctx, batch_id)
    csv_file = read_csv(batch.content, max_rows=settings.max_import_rows)
    today, user_id = ctx.today, ctx.user.id
    try:
        before = load_facts(session).ledger(today).by_customer
        planner, _ = _plan(session, ctx.org, batch, csv_file)
        if missing := [key for key in keys if key not in planner.proposals]:
            raise ConflictError(
                "preview_outdated",
                f"{len(missing)} of these corrections aren't proposed any more. Review them again.",
            )
        _, linked = planner.correct(
            [planner.proposals[key] for key in keys],
            _source_records(session, batch),
            actor_id=user_id,
            reason="Preview",
        )
        after = load_facts(session).ledger(today).by_customer
    finally:
        session.rollback()
    effects = []
    for customer_id in sorted(before.keys() | after.keys()):
        old, new = before.get(customer_id, {}), after.get(customer_id, {})
        for currency in sorted(old.keys() | new.keys()):
            if old.get(currency) != new.get(currency):
                effects.append(Effect(customer_id, currency, old.get(currency), new.get(currency)))
    return effects, len(linked)


def accept_corrections(
    ctx: Context, settings: Settings, batch_id: int, acceptance: Acceptance
) -> ImportBatch:
    """Accept corrections that were left alone when their file was imported."""
    session = ctx.session
    batch = _reviewable(ctx, batch_id)
    if batch.status != BatchStatus.COMMITTED:
        raise ConflictError(
            "not_committed", "Accept the corrections of a preview together with its import."
        )
    csv_file = read_csv(batch.content, max_rows=settings.max_import_rows)
    try:
        # Writing first takes the write lock, and bumps the version that guards this batch.
        flag_modified(batch, "notices")
        session.flush()
        _lock_organization(ctx)
        planner, _ = _plan(session, ctx.org, batch, csv_file)
        sources = _source_records(session, batch)
        chosen = _chosen(planner, acceptance)
        if not chosen:
            raise ConflictError(
                "preview_outdated",
                "Records changed after these corrections were shown, so nothing was changed. "
                "Review them again.",
            )
        _correct(ctx, planner, chosen, sources, acceptance)
        rows = [row for proposal in chosen for row in proposal.rows]
        for row in rows:
            source = sources[row.number]
            source.status = row.status
            source.issues = [issue.as_dict() for issue in row.issues]
            source.entity_type, source.entity_id = row.entity_type, row.entity_id
        batch.corrected_rows += len(rows)
        batch.conflict_rows -= len(rows)
        run_detection(session, as_of=ctx.today, today=ctx.today, actor_id=None, batch_id=batch.id)
        session.commit()
    except (StaleDataError, IntegrityError):
        session.rollback()
        raise _busy() from None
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
