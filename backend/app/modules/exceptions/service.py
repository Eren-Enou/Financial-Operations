"""Detection runs, and the investigation of what they find."""

from collections import defaultdict
from datetime import date
from enum import StrEnum

from sqlalchemy import ColumnElement, and_, or_, select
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
from app.modules.exceptions.rules import evaluate
from app.modules.identity.context import Context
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


def run_detection(session: Session, *, as_of: date, actor_id: int | None) -> DetectionRun:
    """Evaluate every rule and bring the stored exceptions up to date.

    A finding that is already stored keeps its status and history. An exception whose condition
    is gone is marked as no longer detected, and stays for a person to close.
    """
    findings = {f.fingerprint: f for f in evaluate(load_ledger(session, as_of))}
    stored = {e.fingerprint: e for e in session.scalars(select(FinancialException))}
    now = utc_now()
    new = continuing = cleared = 0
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
                first_detected_on=as_of,
                last_detected_on=as_of,
            )
            session.add(exception)
            created.append(exception)
            new += 1
            continue

        continuing += 1
        changes = []
        if not exception.is_current:
            changes.append("Detected again.")
        if exception.severity != finding.severity:
            changes.append(f"Severity changed from {exception.severity} to {finding.severity}.")
        if exception.amount_minor != finding.amount:
            before, after = (
                display(amount, finding.currency)
                if amount is not None and finding.currency
                else "none"
                for amount in (exception.amount_minor, finding.amount)
            )
            changes.append(f"Amount changed from {before} to {after}.")
        exception.title = finding.title[:300]
        exception.explanation = finding.explanation
        exception.severity = finding.severity
        exception.amount_minor = finding.amount
        exception.currency = finding.currency
        exception.last_detected_on = as_of
        exception.is_current = True
        if changes:
            exception.updated_at = now
            session.add(
                ExceptionEvent(
                    exception_id=exception.id, kind="reevaluated", note=" ".join(changes)
                )
            )

    for fingerprint, exception in stored.items():
        if fingerprint not in findings and exception.is_current:
            cleared += 1
            exception.is_current = False
            exception.updated_at = now
            session.add(
                ExceptionEvent(
                    exception_id=exception.id,
                    kind="cleared",
                    note=f"No longer detected as of {as_of}.",
                )
            )

    session.flush()
    for exception in created:
        for entity_type, entity_id in findings[exception.fingerprint].records:
            session.add(
                ExceptionLink(
                    exception_id=exception.id, entity_type=entity_type, entity_id=entity_id
                )
            )
        session.add(
            ExceptionEvent(
                exception_id=exception.id,
                kind="detected",
                to_status=ExceptionStatus.OPEN,
                note=f"Detected by {exception.rule_id} as of {as_of}.",
            )
        )
    run = DetectionRun(
        as_of=as_of,
        new_count=new,
        continuing_count=continuing,
        cleared_count=cleared,
        created_by_id=actor_id,
    )
    session.add(run)
    session.flush()
    audit.record(
        session,
        actor_id=actor_id,
        action="detection.run",
        entity_type="detection_run",
        entity_id=run.id,
        summary=(
            f"Checked records as of {as_of}: {new} new, {continuing} continuing, "
            f"{cleared} no longer detected"
        ),
    )
    session.flush()
    return run


def latest_run(session: Session) -> DetectionRun | None:
    return session.scalars(select(DetectionRun).order_by(DetectionRun.id.desc()).limit(1)).first()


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
