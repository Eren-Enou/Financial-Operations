"""One request for the dashboard. Every figure comes from the module that owns it."""

from collections import Counter
from datetime import date

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from app.modules.audit.api import AuditEventOut, recent_events
from app.modules.exceptions.api import (
    DetectionRunOut,
    ExceptionOut,
    exceptions_out,
    ranked,
    run_out,
)
from app.modules.exceptions.models import FinancialException
from app.modules.exceptions.rules import RULES, Severity
from app.modules.exceptions.service import cleared_untouched, latest_run, needs_attention
from app.modules.identity.context import ContextDep
from app.modules.imports.api import ImportOut, batches_out
from app.modules.imports.models import ImportBatch
from app.modules.receivables.api import Amount, AsOf, TotalsOut, ledger_for, totals_out
from app.modules.records.service import customer_names
from app.modules.workflow.api import (
    PromiseOut,
    PromiseStatus,
    TaskOut,
    TaskStatus,
    promises_out,
    tasks_out,
)
from app.modules.workflow.models import PromiseToPay, Task
from app.money import to_text

router = APIRouter(tags=["Dashboard"])


class SeverityCountOut(BaseModel):
    severity: Severity
    count: int


class RuleCountOut(BaseModel):
    rule_id: str
    rule_name: str
    count: int


class AccountingActivityOut(BaseModel):
    """An invoice, payment or credit, by its own date."""

    type: str
    id: int
    label: str
    customer_id: int
    customer_name: str
    dated_on: date
    amount: Amount
    currency: str


class DashboardOut(BaseModel):
    as_of: date
    currencies: list[TotalsOut]
    last_run: DetectionRunOut | None
    open_exceptions: int
    cleared_exceptions: int
    exceptions_by_severity: list[SeverityCountOut]
    exceptions_by_rule: list[RuleCountOut]
    top_exceptions: list[ExceptionOut]
    open_tasks: int
    overdue_tasks: int
    unassigned_tasks: int
    next_tasks: list[TaskOut]
    promises_past_due: list[PromiseOut]
    recent_imports: list[ImportOut]
    recent_accounting: list[AccountingActivityOut]
    recent_activity: list[AuditEventOut]


@router.get("/dashboard")
def dashboard(ctx: ContextDep, as_of: AsOf = None) -> DashboardOut:
    session = ctx.session
    ledger = ledger_for(ctx, as_of)
    names = customer_names(session)

    exceptions = ranked(list(session.scalars(select(FinancialException).where(needs_attention()))))
    severities = Counter(e.severity for e in exceptions)
    rules = Counter(e.rule_id for e in exceptions)

    tasks = sorted(
        session.scalars(select(Task).where(Task.status != TaskStatus.RESOLVED)),
        key=lambda t: (t.due_on or date.max, t.id),
    )
    promises = session.scalars(
        select(PromiseToPay)
        .where(PromiseToPay.status == PromiseStatus.OPEN, PromiseToPay.expected_on < ledger.as_of)
        .order_by(PromiseToPay.expected_on)
    )
    imports = session.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(5))

    activity = [
        ("invoice", p.invoice.id, p.invoice.number, p.invoice.customer_id, p.invoice.issued_on,
         p.invoice.amount, p.invoice.currency)
        for p in ledger.invoices
    ] + [
        (p.settlement.kind.value, p.settlement.id, p.settlement.external_id,
         p.settlement.customer_id, p.settlement.dated_on, p.settlement.amount,
         p.settlement.currency)
        for p in ledger.settlements
    ]  # fmt: skip
    activity.sort(key=lambda item: (item[4], item[1]), reverse=True)

    return DashboardOut(
        as_of=ledger.as_of,
        currencies=[totals_out(t) for t in ledger.totals.values()],
        last_run=run_out(latest_run(session)),
        open_exceptions=len(exceptions),
        cleared_exceptions=session.scalar(
            select(func.count()).select_from(FinancialException).where(cleared_untouched())
        )
        or 0,
        exceptions_by_severity=[
            SeverityCountOut(severity=s, count=severities[s]) for s in reversed(Severity)
        ],
        exceptions_by_rule=[
            RuleCountOut(rule_id=rule.id, rule_name=rule.name, count=rules[rule.id])
            for rule in RULES
        ],
        top_exceptions=exceptions_out(ctx, exceptions[:6]),
        open_tasks=len(tasks),
        overdue_tasks=sum(t.due_on is not None and t.due_on < ledger.as_of for t in tasks),
        unassigned_tasks=sum(t.assignee_id is None for t in tasks),
        next_tasks=tasks_out(ctx, tasks[:6]),
        promises_past_due=promises_out(ctx, list(promises)),
        recent_imports=batches_out(ctx, list(imports)),
        recent_accounting=[
            AccountingActivityOut(
                type=kind,
                id=record_id,
                label=label,
                customer_id=customer_id,
                customer_name=names[customer_id],
                dated_on=dated_on,
                amount=to_text(amount, currency),
                currency=currency,
            )
            for kind, record_id, label, customer_id, dated_on, amount, currency in activity[:8]
        ],
        recent_activity=recent_events(ctx, 8),
    )
