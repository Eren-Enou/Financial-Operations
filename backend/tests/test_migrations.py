"""Upgrading a database that already holds records."""

import json
import sqlite3
from pathlib import Path

import pytest
from alembic import command

from app.cli import alembic_config, migrate
from app.main import create_app
from tests.conftest import Api, TestClient, _settings

NOW = "2026-12-24 12:00:00.000000"


def insert(db: sqlite3.Connection, table: str, **values: object) -> None:
    names, marks = ", ".join(values), ", ".join("?" * len(values))
    db.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values()))


@pytest.fixture
def old_database(tmp_path: Path) -> Path:
    """The first version's schema, with a duplicate invoice, an unmatched payment and findings."""
    path = tmp_path / "old.db"
    command.upgrade(alembic_config(_settings(path).database_url), "0001")
    db = sqlite3.connect(path)
    base = {"org_id": 1, "created_at": NOW}
    insert(db, "organizations", id=1, name="Org", base_currency="USD", created_at=NOW)
    insert(db, "users", id=1, name="Ada", email="ada@example.com", created_at=NOW)
    insert(db, "memberships", org_id=1, user_id=1, role="Bookkeeper", is_active=1)
    counts = dict.fromkeys(
        ("total_rows", "accepted_rows", "rejected_rows", "conflict_rows", "already_imported_rows",
         "warning_rows"), 0,
    )  # fmt: skip
    insert(
        db, "import_batches", id=1, record_type="invoices", filename="a.csv", file_sha256="x",
        file_size=1, content=b"x", encoding="utf-8", date_format="YYYY-MM-DD", headers="[]",
        mapping=json.dumps({"invoice_number": "invoice_number"}), notices="[]",
        status="committed", created_by_id=1, version=1, **base, **counts,
    )  # fmt: skip
    insert(
        db, "source_records", id=1, org_id=1, batch_id=1, row_number=2, raw="{}",
        status="accepted", issues="[]",
    )  # fmt: skip
    insert(db, "customers", id=1, code="C1", name="Acme", source_record_id=1, **base)
    for i in (1, 2):
        insert(
            db, "invoices", id=i, customer_id=1, number="I-1", number_key="I1",
            issued_on="2026-12-01", due_on="2027-01-31", amount_minor=10000, currency="USD",
            fingerprint="f", occurrence=i - 1, source_record_id=1, **base,
        )  # fmt: skip
    insert(
        db, "payments", id=1, customer_id=1, external_id="P1", received_on="2026-12-05",
        amount_minor=5000, currency="USD", reference="r", source_record_id=1, **base,
    )  # fmt: skip
    insert(
        db, "allocations", id=1, payment_id=1, invoice_reference="NOPE",
        unresolved_reason="invoice_not_found", amount_minor=5000, applied_on="2026-12-05",
        source_record_id=1, **base,
    )  # fmt: skip
    insert(
        db, "detection_runs", id=1, as_of="2026-12-31", new_count=2, continuing_count=0,
        cleared_count=0, **base,
    )  # fmt: skip
    # Exception 3 is an older name for the same duplicate, from before the second copy.
    for i, fingerprint, current, links in (
        (1, "AR-DUP-INV:number:1-2", 1, [("invoice", 1), ("invoice", 2)]),
        (2, "AR-ALLOC:unmatched:1", 1, [("payment", 1)]),
        (3, "AR-DUP-INV:number:1-9", 0, [("invoice", 1)]),
    ):
        insert(
            db, "financial_exceptions", id=i, rule_id=fingerprint.rsplit(":", 2)[0],
            fingerprint=fingerprint, title="t", explanation="e", severity="high",
            classification="potential", status="investigating" if i == 1 else "open",
            customer_id=1, amount_minor=10000 if i == 1 else 5000, currency="USD",
            first_detected_on="2026-12-24", last_detected_on="2026-12-24", is_current=current,
            updated_at=NOW, **base,
        )  # fmt: skip
        for entity_type, entity_id in links:
            insert(
                db, "exception_links", org_id=1, exception_id=i, entity_type=entity_type,
                entity_id=entity_id,
            )  # fmt: skip
        insert(db, "exception_events", exception_id=i, kind="detected", to_status="open", **base)
    db.commit()
    db.close()
    return path


def test_upgrade_keeps_records_and_the_history_of_exceptions(old_database: Path) -> None:
    settings = _settings(old_database)
    migrate(settings.database_url)
    app = create_app(settings)
    with TestClient(app) as client:
        api = Api(client, user=1, org=1)
        run = api.post("/exceptions/run", {})
        # The same two problems, found again under their new names.
        assert (run["new_count"], run["continuing_count"], run["cleared_count"]) == (0, 2, 0)
        rows = {e["id"]: e for e in api.get("/exceptions")["rows"]}
        assert (rows[1]["status"], rows[1]["is_current"]) == ("investigating", True)
        assert (rows[3]["is_current"], rows[3]["status"]) == (False, "open")
        (total,) = api.get("/receivables/summary", as_of="2026-12-31")["currencies"]
        assert (total["outstanding"], total["unapplied_payments"]) == ("200.00", "50.00")
        # The check from before has no snapshot. That is said, and not shown as "no findings".
        assert [c["can_compare"] for c in api.get("/checks")] == [True, False]
        refused = api.get("/changes", 400, start=1)
        assert refused["error"]["code"] == "no_snapshot"
    app.state.engine.dispose()


def test_a_failed_upgrade_leaves_the_database_as_it_was(old_database: Path) -> None:
    db = sqlite3.connect(old_database)
    # A finding that names an allocation which doesn't exist stops the last step.
    db.execute("UPDATE financial_exceptions SET fingerprint = 'AR-ALLOC:unmatched:99' WHERE id = 2")
    db.commit()
    schema = "SELECT name, sql FROM sqlite_master ORDER BY name"
    before = db.execute(schema).fetchall()
    with pytest.raises(Exception, match="No row was found"):
        migrate(_settings(old_database).database_url)
    assert db.execute(schema).fetchall() == before
    assert db.execute("SELECT version_num FROM alembic_version").fetchall() == [("0001",)]
    assert db.execute("SELECT count(*) FROM invoices").fetchone() == (2,)
    db.close()
