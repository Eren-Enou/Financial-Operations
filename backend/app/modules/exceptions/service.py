"""Detection runs, and the investigation of what they find."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from app.db import utc_now
from app.errors import DomainError, NotFoundError
from app.modules.audit import service as audit
from app.modules.exceptions.models import (
    DetectionRun,
    ExceptionEvent,
    ExceptionLink,
    FinancialException,
)
from app.modules.exceptions.rules import Finding, evaluate
from app.modules.identity.context import Context
from app.modules.receivables.history import record_state
from app.modules.receivables.ledger import Ledger
from app.modules.receivables.loading import load_ledger
from app.money import display


class ExceptionStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"


class Outcome(StrEnum):
    """What the investigation concluded. This is how a potential discrepancy gets confirmed."""

    DISCREPANCY_CORRECTED = "discrepancy_corrected"  # Real, and fixed in the source system.
    DISCREPANCY_ACCEPTED = "discrepancy_accepted"  # Real, and left as it is.
    NOT_A_DISCREPANCY = "not_a_discrepancy"


def needs_attention() -> ColumnElement[bool]:
    """Still detected, or picked up by somebody who has yet to conclude.

    Importing invoices before their payments makes paid invoices look overdue for a moment.
    Those findings clear by themselves, and must not bury the ones that are real.
    """
    return or_(
        FinancialException.status == ExceptionStatus.INVESTIGATING,
        and_(
            FinancialException.status == ExceptionStatus.OPEN,
            FinancialException.is_current.is_(True),
        ),
    )


def cleared_untouched() -> ColumnElement[bool]:
    """No longer detected, and nobody has looked at it. Kept for the record, never auto-closed."""
    return and_(
        FinancialException.status == ExceptionStatus.OPEN,
        FinancialException.is_current.is_(False),
    )


def snapshot_of(findings: Iterable[Finding]) -> list[dict[str, Any]]:
    """What a run keeps of its findings, so that it can be compared with another run."""
    return [
        {
            "fingerprint": f.fingerprint,
            "rule_id": f.rule_id,
            "title": f.title[:300],
            "severity": f.severity,
            "customer_id": f.customer_id,
            "amount_minor": f.amount,
            "currency": f.currency,
            "records": [list(record) for record in f.records],
        }
        for f in findings
    ]


def totals_of(ledger: Ledger) -> dict[str, dict[str, int]]:
    return {
        currency: {name: getattr(total, name) for name in SNAPSHOT_TOTALS}
        for currency, total in ledger.totals.items()
    }


SNAPSHOT_TOTALS = (
    "outstanding", "overdue", "unapplied_payments", "unapplied_credits", "over_applied",
    "over_allocated", "net", "open_invoices",
)  # fmt: skip


def run_detection(
    session: Session,
    *,
    as_of: date,
    today: date,
    actor_id: int | None,
    batch_id: int | None = None,
) -> DetectionRun:
    """Evaluate every rule, keep what was found, and bring the exceptions up to date.

    Only a check as of today changes exceptions. One that is already stored keeps its history.
    An exception whose condition is gone is marked as no longer detected, and stays for a
    person to close. One that a person resolved is opened again when it comes back, or when it
    grows beyond what they decided about.
    """
    ledger = load_ledger(session, as_of)
    findings = {f.fingerprint: f for f in evaluate(ledger)}
    is_live = as_of == today
    stored = {e.fingerprint: e for e in session.scalars(select(FinancialException))}
    gone = [e for f, e in stored.items() if f not in findings and e.is_current]
    run = DetectionRun(
        as_of=as_of,
        is_live=is_live,
        new_count=sum(f not in stored for f in findings) if is_live else 0,
        continuing_count=sum(f in stored for f in findings) if is_live else 0,
        cleared_count=len(gone) if is_live else 0,
        created_by_id=actor_id,
        batch_id=batch_id,
        last_event_id=newest_event_id(session),
        record_state=record_state(session),
        findings=snapshot_of(findings.values()),
        totals=totals_of(ledger),
    )
    session.add(run)
    session.flush()
    if is_live:
        _update_exceptions(session, run, findings, stored, gone)
        summary = (
            f"Checked records as of {as_of}: {run.new_count} new, {run.continuing_count} "
            f"continuing, {run.cleared_count} no longer detected"
        )
    else:
        summary = (
            f"Checked records as of {as_of}, for comparison only: {len(findings)} findings. "
            "The current exceptions were not changed"
        )
    audit.record(
        session,
        actor_id=actor_id,
        action="detection.run",
        entity_type="detection_run",
        entity_id=run.id,
        summary=summary,
    )
    session.flush()
    return run


def newest_event_id(session: Session) -> int:
    return session.scalar(select(func.max(ExceptionEvent.id))) or 0


def _update_exceptions(
    session: Session,
    run: DetectionRun,
    findings: dict[str, Finding],
    stored: dict[str, FinancialException],
    gone: list[FinancialException],
) -> None:
    now = utc_now()
    linked = {
        exception_id: set(records)
        for exception_id, records in links_by_exception(
            session, [e.id for f, e in stored.items() if f in findings]
        ).items()
    }

    def log(exception: FinancialException, kind: str, note: str, **more: Any) -> None:
        exception.updated_at = now
        session.add(
            ExceptionEvent(exception_id=exception.id, run_id=run.id, kind=kind, note=note, **more)
        )

    created: list[FinancialException] = []
    for fingerprint, finding in findings.items():
        exception = stored.get(fingerprint)
        if exception is None:
            exception = FinancialException(
                rule_id=finding.rule_id,
                fingerprint=fingerprint,
                title=finding.title[:300],
                explanation=finding.explanation,
                severity=finding.severity,
                classification=finding.classification,
                status=ExceptionStatus.OPEN,
                customer_id=finding.customer_id,
                amount_minor=finding.amount,
                currency=finding.currency,
                first_detected_on=run.as_of,
                last_detected_on=run.as_of,
            )
            session.add(exception)
            created.append(exception)
            continue

        joined = [r for r in finding.records if r not in linked.get(exception.id, set())]
        changes = _describe_changes(exception, finding, len(joined))
        returned = not exception.is_current
        grew = bool(joined) or (finding.amount or 0) > (exception.amount_minor or 0)
        exception.title = finding.title[:300]
        exception.explanation = finding.explanation
        exception.severity = finding.severity
        exception.amount_minor = finding.amount
        exception.currency = finding.currency
        exception.last_detected_on = run.as_of
        exception.is_current = True
        exception.recurrences += returned
        for entity_type, entity_id in joined:
            session.add(
                ExceptionLink(
                    exception_id=exception.id, entity_type=entity_type, entity_id=entity_id
                )
            )
        if exception.status == ExceptionStatus.RESOLVED and (returned or grew):
            # The decision covered what was known then. The earlier outcome stays in the history.
            why = "It was found again after it had been gone." if returned else "It has grown."
            exception.status, exception.outcome = ExceptionStatus.OPEN, None
            log(
                exception,
                "reopened",
                " ".join([why, *changes]),
                from_status=ExceptionStatus.RESOLVED,
                to_status=ExceptionStatus.OPEN,
            )
        elif returned:
            log(exception, "returned", " ".join(["Detected again.", *changes]))
        elif changes:
            log(exception, "reevaluated", " ".join(changes))

    for exception in gone:
        exception.is_current = False
        log(exception, "cleared", f"No longer detected as of {run.as_of}.")

    session.flush()
    for exception in created:
        for entity_type, entity_id in findings[exception.fingerprint].records:
            session.add(
                ExceptionLink(
                    exception_id=exception.id, entity_type=entity_type, entity_id=entity_id
                )
            )
        log(
            exception,
            "detected",
            f"Detected by {exception.rule_id} as of {run.as_of}.",
            to_status=ExceptionStatus.OPEN,
        )


def _describe_changes(exception: FinancialException, finding: Finding, joined: int) -> list[str]:
    changes = []
    if exception.severity != finding.severity:
        changes.append(f"Severity changed from {exception.severity} to {finding.severity}.")
    if exception.amount_minor != finding.amount:
        before, after = (
            display(amount, finding.currency) if amount is not None and finding.currency else "none"
            for amount in (exception.amount_minor, finding.amount)
        )
        changes.append(f"Amount changed from {before} to {after}.")
    if joined:
        changes.append(
            f"{joined} more {'record belongs' if joined == 1 else 'records belong'} to it."
        )
    return changes


def latest_run(session: Session) -> DetectionRun | None:
    """The latest check that brought the exceptions up to date."""
    return session.scalars(
        select(DetectionRun)
        .where(DetectionRun.is_live.is_(True))
        .order_by(DetectionRun.id.desc())
        .limit(1)
    ).first()


def find_exception(session: Session, exception_id: int) -> FinancialException:
    exception = session.scalars(
        select(FinancialException).where(FinancialException.id == exception_id)
    ).one_or_none()
    if exception is None:
        raise NotFoundError("That exception")
    return exception


def links_by_exception(session: Session, ids: list[int]) -> dict[int, list[tuple[str, int]]]:
    links: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for link in session.scalars(
        select(ExceptionLink).where(ExceptionLink.exception_id.in_(ids)).order_by(ExceptionLink.id)
    ):
        links[link.exception_id].append((link.entity_type, link.entity_id))
    return links


def change_status(
    ctx: Context,
    exception_id: int,
    *,
    status: ExceptionStatus,
    note: str | None,
    outcome: Outcome | None,
) -> FinancialException:
    exception = find_exception(ctx.session, exception_id)
    if status == exception.status:
        raise DomainError("no_change", f"This exception is already {status}.")
    if status is ExceptionStatus.RESOLVED:
        if outcome is None:
            raise DomainError("outcome_required", "Choose an outcome to resolve this exception.")
        if not note:
            raise DomainError("explanation_required", "Explain how this was resolved.")
    elif outcome is not None:
        raise DomainError("outcome_not_allowed", "Only a resolved exception has an outcome.")
    before = exception.status
    exception.status = status
    exception.outcome = outcome
    exception.updated_at = utc_now()
    ctx.session.add(
        ExceptionEvent(
            exception_id=exception.id,
            kind="status_changed",
            from_status=before,
            to_status=status,
            outcome=outcome,
            note=note,
            actor_id=ctx.user.id,
        )
    )
    audit.record(
        ctx.session,
        actor_id=ctx.user.id,
        action="exception.status_changed",
        entity_type="exception",
        entity_id=exception.id,
        summary=f"Exception {exception.id} ({exception.rule_id}): {before} to {status}",
        details={"from": before, "to": status, "outcome": outcome},
    )
    return exception


def add_note(ctx: Context, exception_id: int, note: str) -> FinancialException:
    exception = find_exception(ctx.session, exception_id)
    exception.updated_at = utc_now()
    ctx.session.add(
        ExceptionEvent(exception_id=exception.id, kind="note", note=note, actor_id=ctx.user.id)
    )
    return exception
