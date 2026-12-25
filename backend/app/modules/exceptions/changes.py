"""What changed between two checks, and why.

Two things change what the rules find: the records (imports and corrections) and the reporting
date (an unpaid invoice gets older by itself). To tell them apart, the records as they were at
the first check are also evaluated as of the second check's date. That is what would have been
found if nobody had imported anything. The step from the first check to that one is due to the
date, and the step from there to the second check is due to the records.

The other order would be misleading: an invoice that was issued and imported since the first
check doesn't exist on its date, so it would seem to come from the date alone.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, undefer

from app.errors import DomainError, NotFoundError
from app.modules.audit import service as audit
from app.modules.exceptions.models import (
    DetectionRun,
    ExceptionEvent,
    FinancialException,
    ReviewCheckpoint,
)
from app.modules.exceptions.rules import evaluate
from app.modules.exceptions.service import (
    latest_run,
    newest_event_id,
    snapshot_of,
    totals_of,
)
from app.modules.identity.context import Context
from app.modules.imports.models import ImportBatch
from app.modules.receivables.history import facts_at
from app.modules.records.models import RecordCorrection

SEVERITIES = ("low", "medium", "high", "critical")


class ChangeKind(StrEnum):
    NEW = "new"  # Never found before.
    RETURNED = "returned"  # Found before, then gone, and now found again.
    CONTINUING = "continuing"
    NO_LONGER_DETECTED = "no_longer_detected"  # Not the same as resolved.


class Cause(StrEnum):
    RECORDS = "records"  # New, corrected or reversed records.
    DATE = "date"  # The same records on another reporting date.
    BOTH = "both"
    UNKNOWN = "unknown"  # Both changed, and the first check can't be reproduced any more.


@dataclass(frozen=True, slots=True)
class ItemChange:
    fingerprint: str
    kind: ChangeKind
    cause: Cause | None  # Null when nothing changed.
    before: Mapping[str, Any] | None
    after: Mapping[str, Any] | None
    exception: FinancialException | None
    was_reopened: bool

    @property
    def amount_change(self) -> int:
        """In minor units. Zero when one side is missing or the currency differs."""
        if not self.before or not self.after or self.before["currency"] != self.after["currency"]:
            return 0
        return (self.after["amount_minor"] or 0) - (self.before["amount_minor"] or 0)

    @property
    def severity_change(self) -> int:
        """Above zero when it got more severe."""
        if not self.before or not self.after:
            return 0
        old, new = self.before["severity"], self.after["severity"]
        return SEVERITIES.index(new) - SEVERITIES.index(old)


@dataclass(frozen=True, slots=True)
class TotalChange:
    currency: str
    name: str
    before: int
    after: int
    due_to_records: int | None  # Null when the two effects can't be separated.
    due_to_date: int | None


@dataclass(frozen=True, slots=True)
class Comparison:
    start: DetectionRun
    end: DetectionRun
    records_changed: bool
    separable: bool
    items: list[ItemChange]
    totals: list[TotalChange]
    imports: list[ImportBatch]
    corrections: list[RecordCorrection]
    decisions: list[ExceptionEvent]


def find_run(session: Session, run_id: int) -> DetectionRun:
    run = session.scalars(
        select(DetectionRun)
        .where(DetectionRun.id == run_id)
        .options(undefer(DetectionRun.findings), undefer(DetectionRun.record_state))
    ).one_or_none()
    if run is None:
        raise NotFoundError("That check")
    return run


def records_version(session: Session, run_id: int | None = None) -> int:
    """Names the state of the records at a run: the last run that a change to them caused."""
    query = select(func.max(DetectionRun.id)).where(DetectionRun.batch_id.is_not(None))
    if run_id is not None:
        query = query.where(DetectionRun.id <= run_id)
    return session.scalar(query) or 0


def _without_new_records(
    ctx: Context, start: DetectionRun, as_of: date
) -> tuple[dict[str, Any], dict[str, dict[str, int]]] | None:
    """What the records of the first check add up to on another date.

    Null when they no longer give the first check's own result, for example because a newer
    version of the application has other rules. A wrong explanation is worse than none.
    """
    assert start.findings is not None
    if start.record_state is None:
        return None
    facts = facts_at(ctx.session, start.record_state)

    def result(day: date) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
        ledger = facts.ledger(day)
        return {f["fingerprint"]: f for f in snapshot_of(evaluate(ledger))}, totals_of(ledger)

    if result(start.as_of) != ({f["fingerprint"]: f for f in start.findings}, start.totals):
        return None
    return result(as_of)


def _cause(before: Any, without: Any, after: Any) -> Cause | None:
    def state(finding: Any) -> tuple[Any, ...] | None:
        if finding is None:
            return None
        return finding["amount_minor"], finding["currency"], finding["severity"]

    if state(before) == state(after):
        return None
    by_date = state(before) != state(without)
    by_records = state(without) != state(after)
    if by_records and by_date:
        return Cause.BOTH
    return Cause.RECORDS if by_records else Cause.DATE


def compare(
    ctx: Context, start: DetectionRun, end: DetectionRun, *, known_events: int | None = None
) -> Comparison:
    """`known_events` is the last decision that the reader already knew about."""
    session = ctx.session
    if start.findings is None or end.findings is None:
        raise DomainError(
            "no_snapshot",
            "This check was made before the application kept what each check found, so it can't "
            "be compared. Choose a later one.",
        )
    old_version, new_version = (records_version(session, run.id) for run in (start, end))
    if old_version > new_version:
        raise DomainError(
            "wrong_order",
            "The first check already includes records that were imported after the second one. "
            "Swap them.",
        )
    before = {f["fingerprint"]: f for f in start.findings}
    after = {f["fingerprint"]: f for f in end.findings}
    old_totals, new_totals = start.totals or {}, end.totals or {}

    without: tuple[dict[str, Any], dict[str, dict[str, int]]] | None
    if old_version == new_version:
        without = after, new_totals
    elif start.as_of == end.as_of:
        without = before, old_totals
    else:
        without = _without_new_records(ctx, start, end.as_of)

    exceptions = {e.fingerprint: e for e in session.scalars(select(FinancialException))}
    known = _known_by(session, start)
    reopened = set(
        session.scalars(
            select(ExceptionEvent.exception_id).where(
                ExceptionEvent.kind == "reopened",
                ExceptionEvent.run_id > start.id,
                ExceptionEvent.run_id <= end.id,
            )
        )
    )
    items = []
    for fingerprint in {**before, **after}:
        old, new = before.get(fingerprint), after.get(fingerprint)
        exception = exceptions.get(fingerprint)
        if old and new:
            kind = ChangeKind.CONTINUING
        elif old:
            kind = ChangeKind.NO_LONGER_DETECTED
        elif exception and exception.id in known:
            kind = ChangeKind.RETURNED
        else:
            kind = ChangeKind.NEW
        if without is None:
            cause = Cause.UNKNOWN if _cause(old, new, new) else None
        else:
            cause = _cause(old, without[0].get(fingerprint), new)
        items.append(
            ItemChange(
                fingerprint=fingerprint,
                kind=kind,
                cause=cause,
                before=old,
                after=new,
                exception=exception,
                was_reopened=exception is not None and exception.id in reopened,
            )
        )

    return Comparison(
        start=start,
        end=end,
        records_changed=old_version != new_version,
        separable=without is not None,
        items=items,
        totals=_total_changes(old_totals, without and without[1], new_totals),
        imports=_imports_between(session, start, end),
        corrections=_corrections_between(session, start, end),
        decisions=_decisions(session, start, end, known_events),
    )


def _corrections_between(
    session: Session, start: DetectionRun, end: DetectionRun
) -> list[RecordCorrection]:
    first, last = ((run.record_state or {}).get("correction", 0) for run in (start, end))
    return list(
        session.scalars(
            select(RecordCorrection)
            .where(RecordCorrection.id > first, RecordCorrection.id <= last)
            .order_by(RecordCorrection.id)
        )
    )


def _known_by(session: Session, run: DetectionRun) -> set[int]:
    """Exceptions that had been detected when the run was over."""
    return set(
        session.scalars(
            select(ExceptionEvent.exception_id).where(
                ExceptionEvent.kind == "detected",
                (ExceptionEvent.run_id <= run.id) | (ExceptionEvent.id <= run.last_event_id),
            )
        )
    )


def _total_changes(
    before: dict[str, dict[str, int]],
    without: dict[str, dict[str, int]] | None,
    after: dict[str, dict[str, int]],
) -> list[TotalChange]:
    changes = []
    for currency in sorted(before.keys() | after.keys()):
        old, new = before.get(currency, {}), after.get(currency, {})
        middle = without.get(currency, {}) if without is not None else None
        for name in ("outstanding", "overdue", "unapplied_payments", "unapplied_credits", "net"):
            first, last = old.get(name, 0), new.get(name, 0)
            mid = middle.get(name, 0) if middle is not None else None
            changes.append(
                TotalChange(
                    currency=currency,
                    name=name,
                    before=first,
                    after=last,
                    due_to_records=None if mid is None else last - mid,
                    due_to_date=None if mid is None else mid - first,
                )
            )
    return changes


def _imports_between(session: Session, start: DetectionRun, end: DetectionRun) -> list[ImportBatch]:
    runs = select(DetectionRun.batch_id).where(
        DetectionRun.id > start.id, DetectionRun.id <= end.id, DetectionRun.batch_id.is_not(None)
    )
    return list(
        session.scalars(
            select(ImportBatch).where(ImportBatch.id.in_(runs)).order_by(ImportBatch.committed_at)
        )
    )


def _decisions(
    session: Session, start: DetectionRun, end: DetectionRun, known_events: int | None
) -> list[ExceptionEvent]:
    """What people decided since, up to the next live check after the second one."""
    query = select(ExceptionEvent).where(
        ExceptionEvent.kind == "status_changed",
        ExceptionEvent.id > (start.last_event_id if known_events is None else known_events),
    )
    following = session.scalar(
        select(func.min(DetectionRun.last_event_id)).where(DetectionRun.id > end.id)
    )
    if following is not None:
        query = query.where(ExceptionEvent.id <= following)
    return list(session.scalars(query.order_by(ExceptionEvent.id)))


# --- Checkpoints -----------------------------------------------------------------------------


def latest_checkpoint(ctx: Context) -> ReviewCheckpoint | None:
    """The user's own. What a colleague has reviewed is still news to this person."""
    return ctx.session.scalars(
        select(ReviewCheckpoint)
        .where(ReviewCheckpoint.user_id == ctx.user.id)
        .order_by(ReviewCheckpoint.id.desc())
        .limit(1)
    ).first()


def add_checkpoint(ctx: Context, run_id: int, note: str | None) -> ReviewCheckpoint:
    """Record that this person has reviewed what the latest check found."""
    latest = latest_run(ctx.session)
    if latest is None:
        raise DomainError("no_check", "Check the records first. There is nothing to review yet.")
    if latest.id != run_id:
        raise DomainError(
            "newer_check",
            "The records were checked again after this page was loaded. Look at the new changes "
            "before you mark them as reviewed.",
        )
    if find_run(ctx.session, latest.id).findings is None:
        raise DomainError("no_snapshot", "Check the records again first, then mark as reviewed.")
    checkpoint = ReviewCheckpoint(
        run_id=latest.id,
        user_id=ctx.user.id,
        last_event_id=newest_event_id(ctx.session),
        note=note,
    )
    ctx.session.add(checkpoint)
    ctx.session.flush()
    audit.record(
        ctx.session,
        actor_id=ctx.user.id,
        action="review.checkpoint",
        entity_type="detection_run",
        entity_id=latest.id,
        summary=f"Marked the findings as of {latest.as_of} as reviewed",
    )
    return checkpoint
