"""One organization can never see or touch another's data, and records can't be altered."""

import contextlib
from datetime import date
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import delete, exists, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from app.config import Settings
from app.db import OrgScoped, scope_to
from app.errors import ImmutableRecordError, TenantIsolationError
from app.main import create_app
from app.models import AuditEvent, Base, Customer, Invoice, SourceRecord, Task
from tests.conftest import Api, Workspace


@pytest.fixture
def workspace(sample_workspace: Workspace) -> Workspace:
    """In this module the first organization always holds the sample records."""
    return sample_workspace


@pytest.fixture
def both(api: Api, api_b: Api) -> tuple[Api, Api]:
    api_b.load("customers", "customer_id,customer_name\nC-1001,Bravo Only\n")
    api_b.load(
        "invoices",
        "invoice_number,customer_id,invoice_date,due_date,amount\n"
        "INV-2001,C-1001,2026-01-01,2026-01-31,77.00\n",
    )
    return api, api_b


def test_each_organization_sees_only_its_own_figures(both: tuple[Api, Api]) -> None:
    a, b = both
    (total,) = b.get("/receivables/summary", as_of="2026-12-31")["currencies"]
    assert total["outstanding"] == "77.00"
    assert len(a.get("/receivables/customers")["rows"]) == 6
    assert [r["name"] for r in b.get("/receivables/customers")["rows"]] == ["Bravo Only"]
    assert len(b.get("/imports")) == 2
    assert all(e["entity_id"] for e in b.get("/audit"))
    assert {r["customer_name"] for r in b.get("/exceptions")["rows"]} == {"Bravo Only"}
    # The same file is new to another organization.
    assert not b.upload("customers", "customer_id,customer_name\nZ,Zed\n")["is_duplicate"]


def test_other_organizations_records_do_not_exist(both: tuple[Api, Api]) -> None:
    a, b = both
    invoice = a.get("/receivables/invoices", view="all")["rows"][0]
    payment = a.get("/receivables/settlements", kind="payment")["rows"][0]
    exception = a.get("/exceptions")["rows"][0]
    task = a.post("/tasks", {"title": "Private"}, 201)
    batch = a.get("/imports")[0]
    for path in (
        f"/customers/{invoice['customer_id']}",
        f"/invoices/{invoice['id']}",
        f"/settlements/payment/{payment['id']}",
        f"/exceptions/{exception['id']}",
        f"/tasks/{task['id']}",
        f"/imports/{batch['id']}",
        f"/imports/{batch['id']}/rows",
        "/source-records/1",
    ):
        a.get(path)
        b.get(path, 404)
    b.post(f"/imports/{batch['id']}/discard", expect=404)
    b.post(f"/tasks/{task['id']}/resolve", {"resolution": "x"}, 404)
    b.post(f"/exceptions/{exception['id']}/notes", {"note": "x"}, 404)
    b.post("/tasks", {"title": "Reach across", "invoice_id": invoice["id"]}, 404)
    b.post("/tasks", {"title": "Reach across", "exception_id": exception["id"]}, 404)
    b.post("/tasks", {"title": "Not a member", "assignee_id": 2}, 404)


def test_membership_is_required(workspace: Workspace) -> None:
    assert workspace.client.get("/api/dashboard").status_code == 401
    Api(workspace.client, workspace.ben, workspace.org_b).get("/dashboard", 403)
    Api(workspace.client, workspace.ben, 999).get("/dashboard", 403)
    Api(workspace.client, workspace.ada, workspace.org_b).get("/dashboard")


def test_queries_without_an_organization_fail(both: tuple[Api, Api], workspace: Workspace) -> None:
    with workspace.new_session(None) as session:
        with pytest.raises(TenantIsolationError):
            session.scalars(select(Invoice)).all()
        with pytest.raises(TenantIsolationError):
            session.execute(select(Invoice.id, Invoice.amount_minor)).all()
        # Even where the entity is hidden inside a function, no data comes back.
        with contextlib.suppress(TenantIsolationError):
            assert session.scalar(select(func.count()).select_from(Invoice)) == 0


OTHER_INVOICE = aliased(Invoice)
OWNER = Invoice.customer_id == Customer.id


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (select(Invoice.org_id), [2]),
        (select(OTHER_INVOICE.org_id), [2]),
        (select(func.count(Invoice.id)), [1]),
        (select(func.count()).select_from(Invoice), [1]),
        (select(func.sum(Invoice.amount_minor)), [77_00]),
        (select(Invoice.org_id).join(Customer, Customer.code == "C-1001"), [2]),
        (select(Customer.org_id).outerjoin(Invoice, Customer.code == "C-1001"), [2]),
        (select(Customer.org_id).where(Customer.id.in_(select(Invoice.customer_id))), [2]),
        (select(Customer.org_id).where(exists().where(OWNER)), [2]),
        (select(select(func.count(Invoice.id)).scalar_subquery()), [1]),
        (select(Invoice.org_id).union_all(select(OTHER_INVOICE.org_id)), [2, 2]),
        (select(select(Invoice.org_id).cte().c.org_id), [2]),
    ],
)
def test_every_query_shape_is_scoped(
    both: tuple[Api, Api], workspace: Workspace, query: Any, expected: list[int]
) -> None:
    """A filter that skips one shape, such as aliases, would leak through it."""
    with workspace.new_session(2) as session:
        assert list(session.scalars(query)) == expected


def test_lookup_by_id_is_scoped(both: tuple[Api, Api], workspace: Workspace) -> None:
    with workspace.new_session(1) as session:
        foreign = session.scalars(select(Invoice.id)).first()
    with workspace.new_session(2) as session:
        assert session.get(Invoice, foreign) is None
        with pytest.raises(TenantIsolationError):
            scope_to(session, 1)


def test_a_record_that_slips_past_the_filter_is_refused(
    both: tuple[Api, Api], workspace: Workspace
) -> None:
    """The second line of defense, tried with a query that the filter can't see into."""
    with workspace.new_session(2) as session:
        unfiltered = select(Invoice).from_statement(text("SELECT * FROM invoices"))
        with pytest.raises(TenantIsolationError):
            session.scalars(unfiltered).all()


def test_writes_are_checked(both: tuple[Api, Api], workspace: Workspace) -> None:
    with workspace.new_session(2) as session:
        session.add(Task(org_id=1, title="Smuggled", created_by_id=1))
        with pytest.raises(TenantIsolationError):
            session.flush()
    both[0].post("/tasks", {"title": "Belongs to A"}, 201)
    both[1].post("/tasks", {"title": "Belongs to B"}, 201)
    with workspace.new_session(2) as session:
        session.execute(update(Task).values(title="Changed by B"))
        session.commit()
    assert [t["title"] for t in both[0].get("/tasks")] == ["Belongs to A"]
    assert [t["title"] for t in both[1].get("/tasks")] == ["Changed by B"]
    with workspace.new_session(None) as session:
        session.add(Task(title="Nobody's", created_by_id=1))
        with pytest.raises(TenantIsolationError):
            session.flush()


def test_the_database_itself_refuses_links_across_organizations(
    both: tuple[Api, Api], workspace: Workspace
) -> None:
    """Below the ORM, where the session's checks don't run."""
    with workspace.new_session(1) as session:
        foreign = session.scalars(select(Invoice.id)).first()
    with workspace.client.app.state.engine.connect() as connection:  # type: ignore[attr-defined]
        values = {
            "org_id": 2, "title": "x", "status": "open", "priority": "low", "created_by_id": 3,
            "created_at": None, "updated_at": None,
        }  # fmt: skip
        from app.db import utc_now

        values |= {"created_at": utc_now(), "updated_at": utc_now(), "invoice_id": foreign}
        with pytest.raises(IntegrityError):
            connection.execute(insert(Task.__table__).values(**values))


def test_imported_records_can_not_be_altered(workspace: Workspace) -> None:
    def refuses(change) -> None:  # type: ignore[no-untyped-def]
        with workspace.new_session(1) as session, pytest.raises(ImmutableRecordError):
            change(session)
            session.flush()

    def edit(model: type, name: str, value: object):  # type: ignore[no-untyped-def]
        return lambda s: setattr(s.scalars(select(model)).first(), name, value)

    refuses(edit(Invoice, "amount_minor", 1))
    refuses(edit(Invoice, "due_on", date(2030, 1, 1)))
    refuses(edit(SourceRecord, "raw", {}))
    refuses(edit(AuditEvent, "summary", "Nothing happened"))
    refuses(lambda s: s.delete(s.scalars(select(Invoice)).first()))
    refuses(lambda s: s.execute(update(Invoice).values(amount_minor=1)))
    refuses(lambda s: s.execute(delete(AuditEvent)))


def test_every_table_with_an_organization_is_scoped() -> None:
    unscoped = {
        mapper.class_.__name__
        for mapper in Base.registry.mappers
        if "org_id" in mapper.columns and not issubclass(mapper.class_, OrgScoped)
    }
    assert unscoped == {"Membership"}  # Read before the organization is known.


def test_migrations_match_the_models(workspace: Workspace) -> None:
    with workspace.client.app.state.engine.connect() as connection:  # type: ignore[attr-defined]
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_refuses_to_run_in_production() -> None:
    with pytest.raises(RuntimeError, match="no authentication"):
        create_app(Settings(environment="production", database_url="sqlite://"))


def test_only_local_requests_are_answered(workspace: Workspace) -> None:
    app = workspace.client.app
    remote = TestClient(app, client=("203.0.113.9", 1234))
    assert remote.get("/api/health").status_code == 403
    rebound = TestClient(app, base_url="http://attacker.example")
    assert rebound.get("/api/health").status_code == 400
