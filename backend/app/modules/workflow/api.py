"""Tasks, notes, correspondence and promises to pay. Nothing here sends anything."""

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.db import utc_now
from app.errors import DomainError, NotFoundError
from app.modules.audit import service as audit
from app.modules.exceptions.models import ExceptionEvent, FinancialException
from app.modules.exceptions.service import find_exception, links_by_exception
from app.modules.identity.context import Context, ContextDep
from app.modules.identity.models import Membership
from app.modules.identity.service import member_names
from app.modules.records.models import Customer, Invoice
from app.modules.records.service import RecordRef, record_refs, require
from app.modules.workflow.models import Correspondence, PromiseToPay, Task, TaskNote
from app.money import AmountError, parse_amount, to_text

router = APIRouter(tags=["Workflow"])

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]


class TaskStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    WAITING = "waiting"
    RESOLVED = "resolved"


class Priority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class Channel(StrEnum):
    EMAIL = "email"
    PHONE = "phone"
    LETTER = "letter"
    MEETING = "meeting"
    OTHER = "other"


class Direction(StrEnum):
    OUTBOUND = "outbound"
    INBOUND = "inbound"


class CorrespondenceStatus(StrEnum):
    DRAFT = "draft"
    LOGGED = "logged"  # It happened, outside this application.


class PromiseStatus(StrEnum):
    OPEN = "open"
    KEPT = "kept"
    BROKEN = "broken"
    CANCELLED = "cancelled"


class TaskIn(BaseModel):
    title: ShortText
    description: LongText | None = None
    priority: Priority = Priority.NORMAL
    due_on: date | None = None
    assignee_id: int | None = None
    customer_id: int | None = None
    invoice_id: int | None = None
    exception_id: int | None = None


class TaskPatch(BaseModel):
    """Only the fields that are sent change."""

    title: ShortText | None = None
    description: LongText | None = None
    priority: Priority | None = None
    status: TaskStatus | None = None
    due_on: date | None = None
    assignee_id: int | None = None


class TaskOut(BaseModel):
    id: int
    title: str
    description: str | None
    status: TaskStatus
    priority: Priority
    due_on: date | None
    assignee_id: int | None
    assignee: str | None
    customer: RecordRef | None
    invoice: RecordRef | None
    exception_id: int | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    resolved_by: str | None
    resolved_at: datetime | None
    resolution: str | None


class TaskNoteOut(BaseModel):
    id: int
    author: str | None
    body: str
    created_at: datetime


class CorrespondenceIn(BaseModel):
    customer_id: int
    invoice_id: int | None = None
    task_id: int | None = None
    channel: Channel
    direction: Direction = Direction.OUTBOUND
    status: CorrespondenceStatus
    contact: ShortText | None = None
    subject: ShortText | None = None
    body: LongText
    occurred_on: date | None = None


class CorrespondenceOut(BaseModel):
    id: int
    customer: RecordRef | None
    invoice: RecordRef | None
    task_id: int | None
    channel: Channel
    direction: Direction
    status: CorrespondenceStatus
    contact: str | None
    subject: str | None
    body: str
    occurred_on: date | None
    created_by: str | None
    created_at: datetime


class LogDraftIn(BaseModel):
    occurred_on: date


class PromiseIn(BaseModel):
    customer_id: int
    invoice_id: int | None = None
    task_id: int | None = None
    amount: Annotated[str, StringConstraints(max_length=40)]
    currency: str
    promised_on: date
    expected_on: date
    note: LongText | None = None


class PromiseOut(BaseModel):
    id: int
    customer: RecordRef | None
    invoice: RecordRef | None
    task_id: int | None
    amount: str
    currency: str
    promised_on: date
    expected_on: date
    status: PromiseStatus
    note: str | None
    created_by: str | None
    created_at: datetime


class PromiseStatusIn(BaseModel):
    status: PromiseStatus


class TaskDetailOut(TaskOut):
    notes: list[TaskNoteOut]
    correspondence: list[CorrespondenceOut]
    promises: list[PromiseOut]


class NoteIn(BaseModel):
    body: LongText


class ResolveIn(BaseModel):
    resolution: LongText


# --- Helpers ---------------------------------------------------------------------------------


def _find_task(ctx: Context, task_id: int) -> Task:
    return require(ctx.session, Task, task_id, "That task")


def _check_assignee(ctx: Context, user_id: int | None) -> None:
    if user_id is None:
        return
    member = ctx.session.scalar(
        select(Membership.id).where(
            Membership.org_id == ctx.org.id,
            Membership.user_id == user_id,
            Membership.is_active.is_(True),
        )
    )
    if member is None:
        raise NotFoundError("That user")


def _check_links(
    ctx: Context, customer_id: int | None, invoice_id: int | None, task_id: int | None = None
) -> int | None:
    """Check that the records exist here and belong together. Returns the customer's id."""
    if customer_id is not None:
        require(ctx.session, Customer, customer_id, "That customer")
    if invoice_id is not None:
        invoice = require(ctx.session, Invoice, invoice_id, "That invoice")
        if customer_id is not None and invoice.customer_id != customer_id:
            raise DomainError("wrong_customer", "That invoice belongs to another customer.")
        customer_id = invoice.customer_id
    if task_id is not None:
        _find_task(ctx, task_id)
    return customer_id


def _refs(ctx: Context, items: list[Any]) -> dict[tuple[str, int], RecordRef]:
    wanted = [("customer", i.customer_id) for i in items if i.customer_id]
    wanted += [("invoice", i.invoice_id) for i in items if i.invoice_id]
    return record_refs(ctx.session, wanted)


def tasks_out(ctx: Context, tasks: list[Task]) -> list[TaskOut]:
    names, refs = member_names(ctx.session), _refs(ctx, tasks)
    return [
        TaskOut(
            id=t.id,
            title=t.title,
            description=t.description,
            status=TaskStatus(t.status),
            priority=Priority(t.priority),
            due_on=t.due_on,
            assignee_id=t.assignee_id,
            assignee=names.get(t.assignee_id) if t.assignee_id else None,
            customer=refs.get(("customer", t.customer_id)) if t.customer_id else None,
            invoice=refs.get(("invoice", t.invoice_id)) if t.invoice_id else None,
            exception_id=t.exception_id,
            created_by=names.get(t.created_by_id),
            created_at=t.created_at,
            updated_at=t.updated_at,
            resolved_by=names.get(t.resolved_by_id) if t.resolved_by_id else None,
            resolved_at=t.resolved_at,
            resolution=t.resolution,
        )
        for t in tasks
    ]


def _correspondence_out(ctx: Context, items: list[Correspondence]) -> list[CorrespondenceOut]:
    names, refs = member_names(ctx.session), _refs(ctx, items)
    return [
        CorrespondenceOut(
            id=c.id,
            customer=refs.get(("customer", c.customer_id)),
            invoice=refs.get(("invoice", c.invoice_id)) if c.invoice_id else None,
            task_id=c.task_id,
            channel=Channel(c.channel),
            direction=Direction(c.direction),
            status=CorrespondenceStatus(c.status),
            contact=c.contact,
            subject=c.subject,
            body=c.body,
            occurred_on=c.occurred_on,
            created_by=names.get(c.created_by_id),
            created_at=c.created_at,
        )
        for c in items
    ]


def promises_out(ctx: Context, items: list[PromiseToPay]) -> list[PromiseOut]:
    names, refs = member_names(ctx.session), _refs(ctx, items)
    return [
        PromiseOut(
            id=p.id,
            customer=refs.get(("customer", p.customer_id)),
            invoice=refs.get(("invoice", p.invoice_id)) if p.invoice_id else None,
            task_id=p.task_id,
            amount=to_text(p.amount_minor, p.currency),
            currency=p.currency,
            promised_on=p.promised_on,
            expected_on=p.expected_on,
            status=PromiseStatus(p.status),
            note=p.note,
            created_by=names.get(p.created_by_id),
            created_at=p.created_at,
        )
        for p in items
    ]


def _task_detail(ctx: Context, task: Task) -> TaskDetailOut:
    names = member_names(ctx.session)
    notes = ctx.session.scalars(
        select(TaskNote).where(TaskNote.task_id == task.id).order_by(TaskNote.id)
    )
    letters = ctx.session.scalars(
        select(Correspondence).where(Correspondence.task_id == task.id).order_by(Correspondence.id)
    )
    promises = ctx.session.scalars(
        select(PromiseToPay).where(PromiseToPay.task_id == task.id).order_by(PromiseToPay.id)
    )
    return TaskDetailOut(
        **tasks_out(ctx, [task])[0].model_dump(),
        notes=[
            TaskNoteOut(
                id=n.id, author=names.get(n.author_id), body=n.body, created_at=n.created_at
            )
            for n in notes
        ],
        correspondence=_correspondence_out(ctx, list(letters)),
        promises=promises_out(ctx, list(promises)),
    )


def _audit(
    ctx: Context, action: str, entity: str, entity_id: int, summary: str, **more: Any
) -> None:
    audit.record(
        ctx.session,
        actor_id=ctx.user.id,
        action=action,
        entity_type=entity,
        entity_id=entity_id,
        summary=summary,
        details=more,
    )


# --- Tasks -----------------------------------------------------------------------------------


@router.get("/tasks")
def list_tasks(
    ctx: ContextDep,
    status: TaskStatus | None = None,
    active_only: bool = False,
    assignee_id: int | None = None,
    customer_id: int | None = None,
    invoice_id: int | None = None,
) -> list[TaskOut]:
    """Tasks by due date, with undated ones last."""
    query = select(Task)
    if status is not None:
        query = query.where(Task.status == status)
    if active_only:
        query = query.where(Task.status != TaskStatus.RESOLVED)
    if assignee_id is not None:
        query = query.where(Task.assignee_id == assignee_id)
    if customer_id is not None:
        query = query.where(Task.customer_id == customer_id)
    if invoice_id is not None:
        query = query.where(Task.invoice_id == invoice_id)
    tasks = sorted(ctx.session.scalars(query), key=lambda t: (t.due_on or date.max, t.id))
    return tasks_out(ctx, tasks)


@router.post("/tasks", status_code=201)
def create_task(ctx: ContextDep, body: TaskIn) -> TaskDetailOut:
    """Create a task. From an exception, its customer and invoice are filled in when left out."""
    customer_id, invoice_id = body.customer_id, body.invoice_id
    exception: FinancialException | None = None
    if body.exception_id is not None:
        exception = find_exception(ctx.session, body.exception_id)
        invoices = [
            entity_id
            for kind, entity_id in links_by_exception(ctx.session, [exception.id])[exception.id]
            if kind == "invoice"
        ]
        if invoice_id is None and customer_id in (None, exception.customer_id):
            invoice_id = invoices[0] if len(invoices) == 1 else None
        customer_id = customer_id or exception.customer_id
    customer_id = _check_links(ctx, customer_id, invoice_id)
    _check_assignee(ctx, body.assignee_id)
    task = Task(
        title=body.title,
        description=body.description,
        priority=body.priority,
        status=TaskStatus.OPEN,
        due_on=body.due_on,
        assignee_id=body.assignee_id,
        customer_id=customer_id,
        invoice_id=invoice_id,
        exception_id=body.exception_id,
        created_by_id=ctx.user.id,
    )
    ctx.session.add(task)
    ctx.session.flush()
    if exception is not None:
        ctx.session.add(
            ExceptionEvent(
                exception_id=exception.id,
                kind="task_created",
                note=f"Task {task.id} created: {task.title}",
                actor_id=ctx.user.id,
            )
        )
    _audit(ctx, "task.created", "task", task.id, f"Created task {task.id}")
    ctx.session.commit()
    return _task_detail(ctx, task)


@router.get("/tasks/{task_id}")
def get_task(ctx: ContextDep, task_id: int) -> TaskDetailOut:
    return _task_detail(ctx, _find_task(ctx, task_id))


@router.patch("/tasks/{task_id}")
def update_task(ctx: ContextDep, task_id: int, body: TaskPatch) -> TaskDetailOut:
    task = _find_task(ctx, task_id)
    values = body.model_dump(exclude_unset=True)
    for name in ("title", "priority", "status"):
        if name in values and values[name] is None:
            raise DomainError("value_required", f"The {name} can't be empty.")
    if TaskStatus.RESOLVED in (values.get("status"), task.status):
        raise DomainError(
            "use_resolve", "Resolve a task with an explanation, and reopen it before changing it."
        )
    if "assignee_id" in values:
        _check_assignee(ctx, values["assignee_id"])
    changes = {}
    for name, value in values.items():
        before = getattr(task, name)
        if before != value:
            changes[name] = {"from": _plain(before), "to": _plain(value)}
            setattr(task, name, value)
    if changes:
        task.updated_at = utc_now()
        _audit(
            ctx,
            "task.updated",
            "task",
            task.id,
            f"Changed {', '.join(sorted(changes))} of task {task.id}",
            changes=changes,
        )
        ctx.session.commit()
    return _task_detail(ctx, task)


def _plain(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value


@router.post("/tasks/{task_id}/resolve")
def resolve_task(ctx: ContextDep, task_id: int, body: ResolveIn) -> TaskDetailOut:
    task = _find_task(ctx, task_id)
    if task.status == TaskStatus.RESOLVED:
        raise DomainError("no_change", "This task is already resolved.")
    task.status = TaskStatus.RESOLVED
    task.resolution = body.resolution
    task.resolved_by_id = ctx.user.id
    task.resolved_at = task.updated_at = utc_now()
    _audit(ctx, "task.resolved", "task", task.id, f"Resolved task {task.id}")
    ctx.session.commit()
    return _task_detail(ctx, task)


@router.post("/tasks/{task_id}/reopen")
def reopen_task(ctx: ContextDep, task_id: int) -> TaskDetailOut:
    task = _find_task(ctx, task_id)
    if task.status != TaskStatus.RESOLVED:
        raise DomainError("no_change", "This task isn't resolved.")
    # The earlier explanation stays readable in the audit log.
    _audit(
        ctx,
        "task.reopened",
        "task",
        task.id,
        f"Reopened task {task.id}",
        resolution=task.resolution,
    )
    task.status = TaskStatus.OPEN
    task.resolution = task.resolved_by_id = task.resolved_at = None
    task.updated_at = utc_now()
    ctx.session.commit()
    return _task_detail(ctx, task)


@router.post("/tasks/{task_id}/notes", status_code=201)
def add_task_note(ctx: ContextDep, task_id: int, body: NoteIn) -> TaskDetailOut:
    task = _find_task(ctx, task_id)
    ctx.session.add(TaskNote(task_id=task.id, author_id=ctx.user.id, body=body.body))
    task.updated_at = utc_now()
    ctx.session.commit()
    return _task_detail(ctx, task)


# --- Correspondence --------------------------------------------------------------------------


@router.get("/correspondence")
def list_correspondence(ctx: ContextDep, customer_id: int | None = None) -> list[CorrespondenceOut]:
    query = select(Correspondence).order_by(Correspondence.id.desc())
    if customer_id is not None:
        query = query.where(Correspondence.customer_id == customer_id)
    return _correspondence_out(ctx, list(ctx.session.scalars(query)))


@router.post("/correspondence", status_code=201)
def record_correspondence(ctx: ContextDep, body: CorrespondenceIn) -> CorrespondenceOut:
    """Record a contact that took place, or keep a draft. This never sends anything."""
    _check_links(ctx, body.customer_id, body.invoice_id, body.task_id)
    if body.status is CorrespondenceStatus.LOGGED and body.occurred_on is None:
        raise DomainError("date_required", "Enter the date when this took place.")
    if body.status is CorrespondenceStatus.DRAFT and body.occurred_on is not None:
        raise DomainError("date_not_allowed", "A draft has no date until it is sent.")
    item = Correspondence(**body.model_dump(), created_by_id=ctx.user.id)
    ctx.session.add(item)
    ctx.session.flush()
    _audit(
        ctx,
        "correspondence.recorded",
        "correspondence",
        item.id,
        f"Recorded {item.status} {item.channel} correspondence {item.id}",
    )
    ctx.session.commit()
    return _correspondence_out(ctx, [item])[0]


@router.post("/correspondence/{item_id}/log")
def log_draft(ctx: ContextDep, item_id: int, body: LogDraftIn) -> CorrespondenceOut:
    """Mark a draft as sent by the user, outside this application."""
    item = require(ctx.session, Correspondence, item_id, "That correspondence")
    if item.status != CorrespondenceStatus.DRAFT:
        raise DomainError("not_a_draft", "This correspondence is already logged.")
    item.status = CorrespondenceStatus.LOGGED
    item.occurred_on = body.occurred_on
    item.updated_at = utc_now()
    _audit(
        ctx, "correspondence.logged", "correspondence", item.id, f"Logged correspondence {item.id}"
    )
    ctx.session.commit()
    return _correspondence_out(ctx, [item])[0]


# --- Promises to pay -------------------------------------------------------------------------


@router.get("/promises")
def list_promises(
    ctx: ContextDep, customer_id: int | None = None, status: PromiseStatus | None = None
) -> list[PromiseOut]:
    query = select(PromiseToPay).order_by(PromiseToPay.expected_on, PromiseToPay.id)
    if customer_id is not None:
        query = query.where(PromiseToPay.customer_id == customer_id)
    if status is not None:
        query = query.where(PromiseToPay.status == status)
    return promises_out(ctx, list(ctx.session.scalars(query)))


@router.post("/promises", status_code=201)
def record_promise(ctx: ContextDep, body: PromiseIn) -> PromiseOut:
    """Record what a customer promised. It never changes what they owe."""
    _check_links(ctx, body.customer_id, body.invoice_id, body.task_id)
    try:
        amount = parse_amount(body.amount, body.currency)
    except AmountError as error:
        raise DomainError(error.code, error.message) from None
    if amount <= 0:
        raise DomainError("not_positive", "The promised amount must be greater than zero.")
    if body.expected_on < body.promised_on:
        raise DomainError(
            "date_order", "The expected payment date can't be before the date of the promise."
        )
    promise = PromiseToPay(
        **body.model_dump(exclude={"amount"}), amount_minor=amount, created_by_id=ctx.user.id
    )
    ctx.session.add(promise)
    ctx.session.flush()
    _audit(ctx, "promise.recorded", "promise", promise.id, f"Recorded promise to pay {promise.id}")
    ctx.session.commit()
    return promises_out(ctx, [promise])[0]


@router.post("/promises/{promise_id}/status")
def change_promise_status(ctx: ContextDep, promise_id: int, body: PromiseStatusIn) -> PromiseOut:
    promise = require(ctx.session, PromiseToPay, promise_id, "That promise")
    if promise.status == body.status:
        raise DomainError("no_change", f"This promise is already {body.status}.")
    before, promise.status = promise.status, body.status
    promise.updated_at = utc_now()
    _audit(
        ctx,
        "promise.status_changed",
        "promise",
        promise.id,
        f"Promise {promise.id}: {before} to {body.status}",
    )
    ctx.session.commit()
    return promises_out(ctx, [promise])[0]
