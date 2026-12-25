"""Fills an empty database with synthetic books, through the same import pipeline as users."""

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import make_engine, make_session_factory, scope_to
from app.demo import dataset
from app.modules.exceptions import changes
from app.modules.exceptions import service as exceptions
from app.modules.exceptions.models import FinancialException
from app.modules.identity.context import Context
from app.modules.identity.models import Membership, Organization, User
from app.modules.imports import service as imports
from app.modules.imports.models import ImportBatch
from app.modules.imports.types import DateFormat, RecordType
from app.modules.receivables.ledger import Bucket
from app.modules.receivables.loading import load_ledger
from app.modules.reconciliation import service as reconciliation
from app.modules.reconciliation.report import AgedBy, Basis
from app.modules.records.models import Customer
from app.modules.workflow import api as workflow

# Customers that the demo's aging report shows differently. See dataset.aging_report.
AGING_EDITS = ("CUST-004", "CUST-011", "CUST-014", "CUST-016")


def seed_if_empty(settings: Settings, today: date | None = None) -> str:
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    try:
        with factory() as session:
            if session.scalar(select(Organization.id).limit(1)) is not None:
                return "The database already has data, so the demo data wasn't added."
        _seed(factory, settings, today or settings.current_date())
        return "Added synthetic demo data for two organizations."
    finally:
        engine.dispose()


def _seed(factory: sessionmaker[Session], settings: Settings, today: date) -> None:
    with factory() as session:
        main = Organization(name="Harborline Supply Co. (demo)", base_currency="USD")
        small = Organization(name="Juniper & Vale Studio (demo)", base_currency="USD")
        dana = User(name="Dana Whitfield", email="dana@example.com")
        marcus = User(name="Marcus Oyelaran", email="marcus@example.com")
        priya = User(name="Priya Raman", email="priya@example.com")
        session.add_all([main, small, dana, marcus, priya])
        session.flush()
        session.add_all(
            [
                Membership(org_id=main.id, user_id=dana.id, role="Bookkeeper"),
                Membership(org_id=main.id, user_id=marcus.id, role="Controller"),
                Membership(org_id=main.id, user_id=priya.id, role="Receivables"),
                Membership(org_id=small.id, user_id=dana.id, role="Bookkeeper"),
            ]
        )
        session.commit()

    data = dataset.build(today)
    files = [
        (RecordType.CUSTOMERS, "customers.csv", dataset.CUSTOMER_HEAD, data.customers),
        (RecordType.INVOICES, "invoices-opening.csv", dataset.INVOICE_HEAD, data.invoices[0]),
        (RecordType.PAYMENTS, "payments-opening.csv", dataset.PAYMENT_HEAD, data.payments[0]),
        (RecordType.INVOICES, "invoices-last-30-days.csv", dataset.INVOICE_HEAD, data.invoices[1]),
        (RecordType.PAYMENTS, "payments-last-30-days.csv", dataset.PAYMENT_HEAD, data.payments[1]),
        (RecordType.CREDITS, "credits.csv", dataset.CREDIT_HEAD, data.credits),
    ]
    with factory() as session:
        scope_to(session, main.id)
        # The books up to a month ago, reviewed by Dana then. What came since is news.
        earlier = Context(session, main, dana, "Bookkeeper", today - timedelta(days=30))
        _import(earlier, settings, files[:3])
        _review(earlier)
        ctx = Context(session, main, dana, "Bookkeeper", today)
        _import(ctx, settings, files[3:])
        _add_work(ctx, today, marcus.id, priya.id)
        _reconcile(ctx, settings)
        # Left as a preview, so that there are corrections to review.
        _preview(
            ctx, settings, RecordType.INVOICES, "invoices-corrected.csv", dataset.INVOICE_HEAD,
            dataset.corrections(data),
        )  # fmt: skip
    small_files = [
        (RecordType.CUSTOMERS, "customers.csv", dataset.CUSTOMER_HEAD, dataset.SMALL_CUSTOMERS),
        (
            RecordType.INVOICES,
            "invoices.csv",
            dataset.INVOICE_HEAD,
            dataset.small_invoices(today),
        ),
    ]
    with factory() as session:
        scope_to(session, small.id)
        _import(Context(session, small, dana, "Bookkeeper", today), settings, small_files)


def _import(
    ctx: Context,
    settings: Settings,
    files: list[tuple[RecordType, str, dataset.Row, list[dataset.Row]]],
) -> None:
    for record_type, filename, head, rows in files:
        batch = _preview(ctx, settings, record_type, filename, head, rows)
        imports.commit(ctx, settings, batch.id)


def _preview(
    ctx: Context,
    settings: Settings,
    record_type: RecordType,
    filename: str,
    head: dataset.Row,
    rows: list[dataset.Row],
) -> ImportBatch:
    return imports.create_preview(
        ctx,
        settings,
        filename=filename,
        content=dataset.to_csv(head, rows),
        record_type=record_type,
        date_format=DateFormat.ISO,
    )


def _review(ctx: Context) -> None:
    run = exceptions.latest_run(ctx.session)
    assert run is not None
    changes.add_checkpoint(ctx, run.id, "Month-end review")
    ctx.session.commit()


def _reconcile(ctx: Context, settings: Settings) -> None:
    ledger = load_ledger(ctx.session, ctx.today)
    balances = {}
    for customer in ctx.session.scalars(select(Customer).order_by(Customer.code)):
        totals = ledger.by_customer.get(customer.id, {}).get("USD")
        if totals is None or (not totals.outstanding and customer.code not in AGING_EDITS):
            continue
        aged = [totals.buckets[bucket] for bucket in Bucket if bucket is not Bucket.NO_DUE_DATE]
        balances[customer.code] = (customer.name, aged)
    reconciliation.import_report(
        ctx,
        settings,
        reconciliation.ReportRequest(
            filename="aging-summary.csv",
            content=dataset.to_csv(dataset.AGING_HEAD, dataset.aging_report(balances, ctx.today)),
            as_of=ctx.today,
            currency="USD",
            basis=Basis.OPEN_INVOICES,
            aged_by=AgedBy.DUE_DATE,
            date_format=DateFormat.ISO,
            mapping=None,
        ),
    )
    ctx.session.commit()


def _add_work(ctx: Context, today: date, controller: int, receivables: int) -> None:
    """A little follow-up work, so the task and exception screens have something to show."""

    def day(offset: int) -> date:
        return today + timedelta(days=offset)

    def first(rule_id: str) -> FinancialException:
        return ctx.session.scalars(
            select(FinancialException)
            .where(FinancialException.rule_id == rule_id)
            .order_by(FinancialException.amount_minor.desc())
        ).first() or _missing(rule_id)

    duplicate = first("AR-DUP-INV")
    exceptions.change_status(
        ctx,
        duplicate.id,
        status=exceptions.ExceptionStatus.INVESTIGATING,
        note="Comparing both entries with the signed order.",
        outcome=None,
    )
    workflow.create_task(
        ctx,
        workflow.TaskIn(
            title="Check whether the print run was billed twice",
            exception_id=duplicate.id,
            assignee_id=receivables,
            priority=workflow.Priority.HIGH,
            due_on=day(2),
        ),
    )
    workflow.create_task(
        ctx,
        workflow.TaskIn(
            title="Ask for the missing due date",
            exception_id=first("AR-MISSING-INFO").id,
            assignee_id=receivables,
            due_on=day(-1),
        ),
    )
    workflow.create_task(
        ctx,
        workflow.TaskIn(title="Agree the write-off policy for old balances", due_on=day(10)),
    )

    customer = ctx.session.scalars(
        select(Customer).where(Customer.name == "Ironbark Fitness")
    ).one()
    call = workflow.create_task(
        ctx,
        workflow.TaskIn(
            title="Collect the overdue balance from Ironbark Fitness",
            customer_id=customer.id,
            assignee_id=controller,
            priority=workflow.Priority.URGENT,
            due_on=day(1),
        ),
    )
    workflow.add_task_note(
        ctx, call.id, workflow.NoteIn(body="New office manager since last month.")
    )
    workflow.record_correspondence(
        ctx,
        workflow.CorrespondenceIn(
            customer_id=customer.id,
            task_id=call.id,
            channel=workflow.Channel.PHONE,
            status=workflow.CorrespondenceStatus.LOGGED,
            contact="Office manager",
            subject="Overdue balance",
            body="They confirmed the balance and offered a first payment.",
            occurred_on=day(-6),
        ),
    )
    workflow.record_promise(
        ctx,
        workflow.PromiseIn(
            customer_id=customer.id,
            task_id=call.id,
            amount="1500.00",
            currency="USD",
            promised_on=day(-6),
            expected_on=day(-1),
            note="First of several payments.",
        ),
    )


def _missing(rule_id: str) -> FinancialException:
    raise RuntimeError(f"The demo data should trigger {rule_id}, and it didn't.")
