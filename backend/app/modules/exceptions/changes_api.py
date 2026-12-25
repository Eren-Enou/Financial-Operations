from datetime import date, datetime

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import null, select

from app.modules.exceptions import changes, service
from app.modules.exceptions.api import Note
from app.modules.exceptions.changes import Cause, ChangeKind, Comparison, ItemChange
from app.modules.exceptions.models import DetectionRun, FinancialException, ReviewCheckpoint
from app.modules.exceptions.rules import RULES, Severity
from app.modules.exceptions.service import ExceptionStatus, Outcome
from app.modules.identity.context import Context, ContextDep
from app.modules.identity.service import member_names
from app.modules.imports.models import ImportBatch
from app.modules.records.api import CorrectionOut, corrections_out
from app.modules.records.service import RecordRef, customer_names, record_refs
from app.money import to_text

router = APIRouter(tags=["Changes"])


class CheckOut(BaseModel):
    """A stored check, which can be a starting point for a comparison."""

    id: int
    as_of: date
    is_live: bool
    created_at: datetime
    checked_by: str | None
    import_id: int | None
    import_filename: str | None
    can_compare: bool


class CheckpointOut(BaseModel):
    id: int
    run_id: int
    as_of: date
    reviewed_by: str | None
    note: str | None
    created_at: datetime


class ItemChangeOut(BaseModel):
    kind: ChangeKind
    cause: Cause | None
    exception_id: int | None
    rule_id: str
    rule_name: str
    title: str
    customer_id: int | None
    customer_name: str | None
    currency: str | None
    amount_before: str | None
    amount_after: str | None
    amount_change: str | None
    severity_before: Severity | None
    severity_after: Severity | None
    severity_raised: bool
    severity_lowered: bool
    # As they are now. A finding that is gone keeps its status until a person decides.
    status: ExceptionStatus | None
    outcome: Outcome | None
    was_reopened: bool
    recurrences: int
    records: list[RecordRef]


class TotalChangeOut(BaseModel):
    currency: str
    name: str
    before: str
    after: str
    change: str
    due_to_records: str | None
    due_to_date: str | None


class ImportSinceOut(BaseModel):
    id: int
    record_type: str
    filename: str
    added_rows: int
    corrected_rows: int
    conflict_rows: int
    committed_at: datetime | None


class DecisionOut(BaseModel):
    exception_id: int
    title: str
    from_status: ExceptionStatus | None
    to_status: ExceptionStatus | None
    outcome: Outcome | None
    note: str | None
    actor: str | None
    created_at: datetime


class ComparisonOut(BaseModel):
    start: CheckOut
    end: CheckOut
    date_changed: bool
    records_changed: bool
    # False when both changed and their effects can't be told apart.
    separable: bool
    items: list[ItemChangeOut]
    totals: list[TotalChangeOut]
    imports: list[ImportSinceOut]
    corrections: list[CorrectionOut]
    decisions: list[DecisionOut]


class ChangesOut(BaseModel):
    """`comparison` is null until there are two checks to compare."""

    checkpoint: CheckpointOut | None
    latest: CheckOut | None
    comparison: ComparisonOut | None


class CheckpointIn(BaseModel):
    run_id: int
    note: Note | None = None


def _checks_out(ctx: Context, runs: list[DetectionRun]) -> list[CheckOut]:
    names = member_names(ctx.session)
    ids = {run.id for run in runs}
    files = {
        i: name for i, name in ctx.session.execute(select(ImportBatch.id, ImportBatch.filename))
    }
    # Asks the database, because loading every snapshot only to see if there is one is slow.
    comparable = set(
        ctx.session.scalars(
            select(DetectionRun.id).where(
                DetectionRun.id.in_(ids),
                DetectionRun.findings.is_not(null()),
            )
        )
    )
    return [
        CheckOut(
            id=run.id,
            as_of=run.as_of,
            is_live=run.is_live,
            created_at=run.created_at,
            checked_by=names.get(run.created_by_id) if run.created_by_id else None,
            import_id=run.batch_id,
            import_filename=files.get(run.batch_id) if run.batch_id else None,
            can_compare=run.id in comparable,
        )
        for run in runs
    ]


def _checkpoint_out(ctx: Context, checkpoint: ReviewCheckpoint) -> CheckpointOut:
    return CheckpointOut(
        id=checkpoint.id,
        run_id=checkpoint.run_id,
        as_of=changes.find_run(ctx.session, checkpoint.run_id).as_of,
        reviewed_by=member_names(ctx.session).get(checkpoint.user_id),
        note=checkpoint.note,
        created_at=checkpoint.created_at,
    )


def _amount(finding: object, currency: str | None) -> str | None:
    if not isinstance(finding, dict) or finding["amount_minor"] is None or currency is None:
        return None
    return to_text(finding["amount_minor"], currency)


def _items_out(ctx: Context, items: list[ItemChange]) -> list[ItemChangeOut]:
    names = customer_names(ctx.session)
    rule_names = {rule.id: rule.name for rule in RULES}
    refs = record_refs(
        ctx.session,
        ((kind, i) for item in items for kind, i in (item.after or item.before or {})["records"]),
    )
    out = []
    for item in items:
        shown = item.after or item.before
        assert shown is not None
        currency, exception = shown["currency"], item.exception
        out.append(
            ItemChangeOut(
                kind=item.kind,
                cause=item.cause,
                exception_id=exception.id if exception else None,
                rule_id=shown["rule_id"],
                rule_name=rule_names.get(shown["rule_id"], shown["rule_id"]),
                title=shown["title"],
                customer_id=shown["customer_id"],
                customer_name=names.get(shown["customer_id"]),
                currency=currency,
                amount_before=_amount(item.before, currency),
                amount_after=_amount(item.after, currency),
                amount_change=(
                    to_text(item.amount_change, currency)
                    if currency and item.before and item.after
                    else None
                ),
                severity_before=Severity(item.before["severity"]) if item.before else None,
                severity_after=Severity(item.after["severity"]) if item.after else None,
                severity_raised=item.severity_change > 0,
                severity_lowered=item.severity_change < 0,
                status=ExceptionStatus(exception.status) if exception else None,
                outcome=Outcome(exception.outcome) if exception and exception.outcome else None,
                was_reopened=item.was_reopened,
                recurrences=exception.recurrences if exception else 0,
                records=[refs[(kind, i)] for kind, i in shown["records"] if (kind, i) in refs],
            )
        )
    order = {severity: rank for rank, severity in enumerate(reversed(changes.SEVERITIES))}
    out.sort(key=lambda i: (order[str(i.severity_after or i.severity_before)], i.rule_id, i.title))
    return out


def _comparison_out(ctx: Context, found: Comparison) -> ComparisonOut:
    names = member_names(ctx.session)
    titles = {
        i: title
        for i, title in ctx.session.execute(
            select(FinancialException.id, FinancialException.title).where(
                FinancialException.id.in_({event.exception_id for event in found.decisions})
            )
        )
    }
    start, end = _checks_out(ctx, [found.start, found.end])
    return ComparisonOut(
        start=start,
        end=end,
        date_changed=start.as_of != end.as_of,
        records_changed=found.records_changed,
        separable=found.separable,
        items=_items_out(ctx, found.items),
        totals=[
            TotalChangeOut(
                currency=t.currency,
                name=t.name,
                before=to_text(t.before, t.currency),
                after=to_text(t.after, t.currency),
                change=to_text(t.after - t.before, t.currency),
                due_to_records=(
                    None if t.due_to_records is None else to_text(t.due_to_records, t.currency)
                ),
                due_to_date=None if t.due_to_date is None else to_text(t.due_to_date, t.currency),
            )
            for t in found.totals
        ],
        imports=[
            ImportSinceOut(
                id=batch.id,
                record_type=batch.record_type,
                filename=batch.filename,
                added_rows=batch.accepted_rows,
                corrected_rows=batch.corrected_rows,
                conflict_rows=batch.conflict_rows,
                committed_at=batch.committed_at,
            )
            for batch in found.imports
        ],
        corrections=corrections_out(ctx, found.corrections),
        decisions=[
            DecisionOut(
                exception_id=event.exception_id,
                title=titles[event.exception_id],
                from_status=ExceptionStatus(event.from_status) if event.from_status else None,
                to_status=ExceptionStatus(event.to_status) if event.to_status else None,
                outcome=Outcome(event.outcome) if event.outcome else None,
                note=event.note,
                actor=names.get(event.actor_id) if event.actor_id else None,
                created_at=event.created_at,
            )
            for event in found.decisions
        ],
    )


@router.get("/checks")
def list_checks(ctx: ContextDep) -> list[CheckOut]:
    """The latest checks, newest first."""
    runs = ctx.session.scalars(select(DetectionRun).order_by(DetectionRun.id.desc()).limit(100))
    return _checks_out(ctx, list(runs))


@router.get("/changes")
def get_changes(ctx: ContextDep, start: int | None = None, end: int | None = None) -> ChangesOut:
    """Compare two checks.

    Left out, `start` is the check that the user last marked as reviewed, and `end` is the
    latest check as of today.
    """
    session = ctx.session
    checkpoint = changes.latest_checkpoint(ctx)
    latest = service.latest_run(session)
    known_events = None
    if start is None and checkpoint is not None:
        start, known_events = checkpoint.run_id, checkpoint.last_event_id
    comparison = None
    if start is not None and latest is not None:
        found = changes.compare(
            ctx,
            changes.find_run(session, start),
            changes.find_run(session, end or latest.id),
            known_events=known_events,
        )
        comparison = _comparison_out(ctx, found)
    return ChangesOut(
        checkpoint=_checkpoint_out(ctx, checkpoint) if checkpoint else None,
        latest=_checks_out(ctx, [latest])[0] if latest else None,
        comparison=comparison,
    )


@router.post("/review-checkpoints", status_code=201)
def add_checkpoint(ctx: ContextDep, body: CheckpointIn) -> CheckpointOut:
    """Mark the latest check as reviewed. The next comparison starts from it."""
    checkpoint = changes.add_checkpoint(ctx, body.run_id, body.note)
    ctx.session.commit()
    return _checkpoint_out(ctx, checkpoint)
