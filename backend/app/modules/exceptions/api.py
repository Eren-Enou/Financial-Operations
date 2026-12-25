from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.modules.exceptions import service
from app.modules.exceptions.models import (
    DetectionRun,
    ExceptionEvent,
    ExceptionLink,
    FinancialException,
)
from app.modules.exceptions.rules import RULES, Classification, Severity
from app.modules.exceptions.service import ExceptionStatus, Outcome
from app.modules.identity.context import Context, ContextDep
from app.modules.identity.service import member_names
from app.modules.records.service import RecordRef, customer_names, record_refs
from app.modules.workflow.models import Task
from app.money import to_text

router = APIRouter(tags=["Exceptions"])

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
SEVERITY_ORDER = {s: i for i, s in enumerate(("critical", "high", "medium", "low"))}


class RuleOut(BaseModel):
    id: str
    name: str
    description: str
    classification: Classification


class DetectionRunOut(BaseModel):
    id: int
    as_of: date
    is_live: bool  # False for a check as of another date, which changes no exception.
    new_count: int
    continuing_count: int
    cleared_count: int
    created_at: datetime


class ExceptionOut(BaseModel):
    id: int
    rule_id: str
    rule_name: str
    title: str
    explanation: str
    severity: Severity
    classification: Classification
    status: ExceptionStatus
    outcome: Outcome | None
    customer_id: int | None
    customer_name: str | None
    amount: str | None
    currency: str | None
    first_detected_on: date
    last_detected_on: date
    is_current: bool
    recurrences: int
    created_at: datetime
    updated_at: datetime
    records: list[RecordRef]


class ExceptionsOut(BaseModel):
    last_run: DetectionRunOut | None
    rows: list[ExceptionOut]


class ExceptionEventOut(BaseModel):
    id: int
    kind: str
    from_status: ExceptionStatus | None
    to_status: ExceptionStatus | None
    outcome: Outcome | None
    note: str | None
    actor: str | None
    created_at: datetime


class LinkedTaskOut(BaseModel):
    id: int
    title: str
    status: str


class ExceptionDetailOut(ExceptionOut):
    events: list[ExceptionEventOut]
    tasks: list[LinkedTaskOut]


class RunIn(BaseModel):
    as_of: date | None = None


class StatusIn(BaseModel):
    status: ExceptionStatus
    note: Note | None = None
    outcome: Outcome | None = None


class NoteIn(BaseModel):
    note: Note


def run_out(run: DetectionRun | None) -> DetectionRunOut | None:
    return DetectionRunOut.model_validate(run, from_attributes=True) if run else None


def exceptions_out(ctx: Context, exceptions: list[FinancialException]) -> list[ExceptionOut]:
    links = service.links_by_exception(ctx.session, [e.id for e in exceptions])
    refs = record_refs(ctx.session, (link for group in links.values() for link in group))
    names = customer_names(ctx.session)
    rule_names = {rule.id: rule.name for rule in RULES}
    return [
        ExceptionOut(
            id=e.id,
            rule_id=e.rule_id,
            rule_name=rule_names.get(e.rule_id, e.rule_id),
            title=e.title,
            explanation=e.explanation,
            severity=Severity(e.severity),
            classification=Classification(e.classification),
            status=ExceptionStatus(e.status),
            outcome=Outcome(e.outcome) if e.outcome else None,
            customer_id=e.customer_id,
            customer_name=names.get(e.customer_id) if e.customer_id else None,
            amount=(
                to_text(e.amount_minor, e.currency)
                if e.amount_minor is not None and e.currency
                else None
            ),
            currency=e.currency,
            first_detected_on=e.first_detected_on,
            last_detected_on=e.last_detected_on,
            is_current=e.is_current,
            recurrences=e.recurrences,
            created_at=e.created_at,
            updated_at=e.updated_at,
            records=[refs[link] for link in links[e.id] if link in refs],
        )
        for e in exceptions
    ]


def ranked(exceptions: list[FinancialException]) -> list[FinancialException]:
    """Most severe first, then the largest amount."""
    return sorted(
        exceptions, key=lambda e: (SEVERITY_ORDER[e.severity], -(e.amount_minor or 0), e.id)
    )


def _detail(ctx: Context, exception_id: int) -> ExceptionDetailOut:
    exception = service.find_exception(ctx.session, exception_id)
    names = member_names(ctx.session)
    events = ctx.session.scalars(
        select(ExceptionEvent)
        .where(ExceptionEvent.exception_id == exception.id)
        .order_by(ExceptionEvent.id)
    )
    tasks = ctx.session.scalars(
        select(Task).where(Task.exception_id == exception.id).order_by(Task.id)
    )
    return ExceptionDetailOut(
        **exceptions_out(ctx, [exception])[0].model_dump(),
        events=[
            ExceptionEventOut(
                id=event.id,
                kind=event.kind,
                from_status=event.from_status,
                to_status=event.to_status,
                outcome=event.outcome,
                note=event.note,
                actor=names.get(event.actor_id) if event.actor_id else None,
                created_at=event.created_at,
            )
            for event in events
        ],
        tasks=[LinkedTaskOut.model_validate(task, from_attributes=True) for task in tasks],
    )


@router.get("/exceptions/rules")
def list_rules() -> list[RuleOut]:
    return [
        RuleOut(
            id=rule.id,
            name=rule.name,
            description=rule.description,
            classification=Classification(rule.classification),
        )
        for rule in RULES
    ]


@router.get("/exceptions")
def list_exceptions(
    ctx: ContextDep,
    status: ExceptionStatus | None = None,
    active_only: bool = False,
    cleared_only: bool = False,
    rule_id: str | None = None,
    severity: Severity | None = None,
    classification: Classification | None = None,
    customer_id: int | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
) -> ExceptionsOut:
    """Exceptions, most severe first.

    `active_only` keeps what needs attention: still detected, or under investigation.
    `cleared_only` keeps what is no longer detected and that nobody picked up.
    """
    query = select(FinancialException)
    if status is not None:
        query = query.where(FinancialException.status == status)
    if active_only:
        query = query.where(service.needs_attention())
    if cleared_only:
        query = query.where(service.cleared_untouched())
    if rule_id is not None:
        query = query.where(FinancialException.rule_id == rule_id)
    if severity is not None:
        query = query.where(FinancialException.severity == severity)
    if classification is not None:
        query = query.where(FinancialException.classification == classification)
    if customer_id is not None:
        query = query.where(FinancialException.customer_id == customer_id)
    if entity_type is not None and entity_id is not None:
        query = query.where(
            FinancialException.id.in_(
                select(ExceptionLink.exception_id).where(
                    ExceptionLink.entity_type == entity_type,
                    ExceptionLink.entity_id == entity_id,
                )
            )
        )
    found = ranked(list(ctx.session.scalars(query)))
    return ExceptionsOut(
        last_run=run_out(service.latest_run(ctx.session)), rows=exceptions_out(ctx, found)
    )


@router.post("/exceptions/run")
def run_detection(ctx: ContextDep, body: RunIn) -> DetectionRunOut:
    """Check every record against every rule.

    Only a check as of today updates the exceptions. For another date, the result is kept to
    compare with.
    """
    run = service.run_detection(
        ctx.session, as_of=body.as_of or ctx.today, today=ctx.today, actor_id=ctx.user.id
    )
    ctx.session.commit()
    return DetectionRunOut.model_validate(run, from_attributes=True)


@router.get("/exceptions/{exception_id}")
def get_exception(ctx: ContextDep, exception_id: int) -> ExceptionDetailOut:
    return _detail(ctx, exception_id)


@router.post("/exceptions/{exception_id}/status")
def change_status(ctx: ContextDep, exception_id: int, body: StatusIn) -> ExceptionDetailOut:
    service.change_status(
        ctx, exception_id, status=body.status, note=body.note, outcome=body.outcome
    )
    ctx.session.commit()
    return _detail(ctx, exception_id)


@router.post("/exceptions/{exception_id}/notes")
def add_note(ctx: ContextDep, exception_id: int, body: NoteIn) -> ExceptionDetailOut:
    service.add_note(ctx, exception_id, body.note)
    ctx.session.commit()
    return _detail(ctx, exception_id)
