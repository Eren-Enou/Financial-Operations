import pytest
from sqlalchemy import func, select

from app.models import Allocation, Invoice, Payment, SourceRecord
from tests.conftest import SAMPLES, Api, Workspace

CUSTOMERS = "customer_id,customer_name\nC1,Acme\nC2,Bolt\n"
INVOICE_HEAD = "invoice_number,customer_id,invoice_date,due_date,amount,currency\n"
PAYMENT_HEAD = (
    "payment_id,customer_id,payment_date,payment_amount,reference,"
    "invoice_number,applied_amount,applied_date\n"
)


def statuses(api: Api, batch: dict) -> list[str]:
    return [row["status"] for row in api.rows(batch)]


def codes(row: dict) -> set[str]:
    return {issue["code"] for issue in row["issues"]}


def outstanding(api: Api, **params: object) -> str | None:
    currencies = api.get("/receivables/summary", as_of="2026-12-31", **params)["currencies"]
    return next((c["outstanding"] for c in currencies if c["currency"] == "USD"), None)


def test_preview_writes_no_accounting_records(api: Api, workspace: Workspace) -> None:
    api.load("customers", CUSTOMERS)
    batch = api.upload("invoices", INVOICE_HEAD + "I1,C1,2026-01-01,2026-01-31,10.00,USD\n")
    assert (batch["status"], batch["accepted_rows"]) == ("previewed", 1)
    with workspace.new_session(1) as session:
        assert session.scalar(select(func.count(Invoice.id))) == 0


def test_every_problem_in_a_row_is_reported_and_only_good_rows_are_imported(api: Api) -> None:
    api.load("customers", (SAMPLES / "customers.csv").read_bytes())
    batch = api.upload("invoices", (SAMPLES / "invoices-with-errors.csv").read_bytes())
    rows = {row["row_number"]: row for row in api.rows(batch)}
    assert {number: row["status"] for number, row in rows.items()} == {
        2: "accepted", 3: "rejected", 4: "rejected", 5: "rejected", 6: "rejected",
        7: "rejected", 8: "rejected", 9: "accepted", 10: "rejected", 11: "rejected",
    }  # fmt: skip
    assert codes(rows[3]) == {"missing_value"}
    assert codes(rows[4]) == {"unknown_customer"}
    assert codes(rows[5]) == {"invalid_date"}
    assert codes(rows[6]) == {"too_many_decimals"}
    assert codes(rows[7]) == {"not_positive"}
    assert codes(rows[8]) == {"unsupported_currency"}
    assert codes(rows[9]) == {"missing_due_date"}
    assert "misaligned_row" in codes(rows[11])
    # The preserved row keeps every cell, including the one that made it misaligned.
    assert "The comma in the amount is not quoted" in rows[11]["raw"].values()

    done = api.commit(batch)
    assert (done["accepted_rows"], done["rejected_rows"], done["warning_rows"]) == (2, 8, 1)
    assert outstanding(api) == "435.00"


def test_missing_amount_is_an_error_and_not_zero(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    batch = api.upload("invoices", INVOICE_HEAD + "I1,C1,2026-01-01,2026-01-31, ,USD\n")
    (row,) = api.rows(batch)
    assert row["status"] == "rejected"
    assert "never treated as zero" in row["issues"][0]["message"]
    assert api.commit(batch, expect=400)["error"]["code"] == "nothing_to_import"


def test_source_rows_are_kept_exactly_as_uploaded(sample_api: Api) -> None:
    invoice = sample_api.get("/receivables/invoices", view="all", q="INV-2005")["rows"][0]
    detail = sample_api.get(f"/invoices/{invoice['id']}")
    source = sample_api.get(f"/source-records/{detail['source_record_id']}")
    assert invoice["amount"] == "5000.00"
    assert source["raw"]["amount"] == "$5,000.00"  # Not normalized.
    assert (source["filename"], source["row_number"]) == ("test.csv", 6)
    assert (source["entity_type"], source["entity_id"]) == ("invoice", invoice["id"])


def test_same_file_twice_is_refused(sample_api: Api) -> None:
    before = outstanding(sample_api)
    batch = sample_api.upload("invoices", (SAMPLES / "invoices.csv").read_bytes())
    assert batch["is_duplicate"]
    assert set(statuses(sample_api, batch)) == {"already_imported"}
    assert sample_api.commit(batch, expect=409)["error"]["code"] == "duplicate_import"
    assert outstanding(sample_api) == before


def test_same_preview_commits_once(api: Api) -> None:
    batch = api.upload("customers", CUSTOMERS)
    api.commit(batch)
    assert api.commit(batch, expect=409)["error"]["code"] == "not_a_preview"


def test_overlapping_file_adds_only_what_is_new(sample_api: Api) -> None:
    content = (SAMPLES / "invoices.csv").read_text()
    batch = sample_api.upload(
        "invoices", content + "INV-3000,C-1001,2026-12-15,2027-01-14,50.00,USD,,\n"
    )
    assert not batch["is_duplicate"]
    assert (batch["already_imported_rows"], batch["accepted_rows"]) == (11, 1)
    sample_api.commit(batch)
    assert outstanding(sample_api) == "12445.25"


def test_equal_rows_in_one_file_are_two_records_and_stay_two(
    sample_api: Api, sample_workspace: Workspace
) -> None:
    def count() -> int:
        with sample_workspace.new_session(1) as session:
            return session.scalar(
                select(func.count(Invoice.id)).where(Invoice.number == "INV-2008")
            )

    assert count() == 2
    head, *lines = (SAMPLES / "invoices.csv").read_text().splitlines()
    twins = [line for line in lines if line.startswith("INV-2008")]
    # The same two again, and then a third.
    batch = sample_api.upload("invoices", "\n".join([head, *twins, twins[0]]) + "\n")
    assert statuses(sample_api, batch) == ["already_imported", "already_imported", "accepted"]
    sample_api.commit(batch)
    assert count() == 3


def test_changed_invoice_is_a_conflict_and_the_stored_one_stays(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load("invoices", INVOICE_HEAD + "I1,C1,2026-01-01,2026-01-31,100.00,USD\n")
    batch = api.upload(
        "invoices",
        INVOICE_HEAD
        + "i1,C1,2026-01-01,2026-01-31,120.00,USD\nI2,C1,2026-01-01,2026-01-31,5.00,USD\n",
    )
    conflict, fresh = api.rows(batch)
    assert (conflict["status"], fresh["status"]) == ("conflict", "accepted")
    assert "USD 100.00 here and USD 120.00 in the file" in conflict["issues"][0]["message"]
    api.commit(batch)
    assert outstanding(api) == "105.00"


def test_new_invoice_reusing_a_number_next_to_the_stored_one_is_imported(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    old = "I1,C1,2026-01-01,2026-01-31,100.00,USD\n"
    api.load("invoices", INVOICE_HEAD + old)
    # The file still holds the stored invoice, so the other row is a second record.
    batch = api.upload("invoices", INVOICE_HEAD + old + "I1,C1,2026-02-01,2026-03-03,70.00,USD\n")
    assert statuses(api, batch) == ["already_imported", "accepted"]


def test_customer_conflicts_and_repeats(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    batch = api.upload(
        "customers", "customer_id,customer_name\nC1,Acme\nC2,Bolt Ltd\nC3,Cog\nC3,Cog\n"
    )
    assert statuses(api, batch) == ["already_imported", "conflict", "accepted", "rejected"]


def test_payment_split_over_two_invoices_is_one_payment(
    sample_api: Api, sample_workspace: Workspace
) -> None:
    with sample_workspace.new_session(1) as session:
        payment = session.scalars(select(Payment).where(Payment.external_id == "PMT-3003")).one()
        lines = session.scalars(
            select(Allocation.amount_minor)
            .where(Allocation.payment_id == payment.id)
            .order_by(Allocation.id)
        ).all()
    assert (payment.amount_minor, list(lines)) == (1650_75, [1500_00, 150_75])


def test_one_bad_row_rejects_the_whole_payment(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    batch = api.upload(
        "payments",
        PAYMENT_HEAD
        + "P1,C1,2026-02-01,100.00,,I1,60.00,\n"
        + "P1,C1,2026-02-01,100.00,,I2,oops,\n"
        + "P2,C1,2026-02-01,100.00,,I1,60.00,\n"
        + "P2,C1,2026-02-01,999.00,,I2,40.00,\n"
        + "P3,C1,2026-02-01,100.00,,I1,,\n",
    )
    rows = api.rows(batch)
    assert {row["status"] for row in rows} == {"rejected"}
    assert codes(rows[0]) == {"group_rejected"}
    assert codes(rows[2]) == codes(rows[3]) == {"inconsistent_rows"}
    assert codes(rows[4]) == {"missing_value"}  # The applied amount is never assumed.


def test_payment_before_its_invoice_is_linked_when_the_invoice_arrives(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load("payments", PAYMENT_HEAD + "P1,C1,2026-02-01,40.00,r1,I1,40.00,\n")
    totals = api.get("/receivables/summary", as_of="2026-12-31")["currencies"][0]
    assert totals["unapplied_payments"] == "40.00"
    api.load("invoices", INVOICE_HEAD + "I1,C1,2026-01-01,2026-01-31,100.00,USD\n")
    totals = api.get("/receivables/summary", as_of="2026-12-31")["currencies"][0]
    assert (totals["outstanding"], totals["unapplied_payments"]) == ("60.00", "0.00")
    event = next(e for e in api.get("/audit") if e["action"] == "import.committed")
    assert len(event["details"]["allocations_linked"]) == 1


def test_later_application_of_a_known_payment_is_added(api: Api, workspace: Workspace) -> None:
    api.load("customers", CUSTOMERS)
    api.load("invoices", INVOICE_HEAD + "I1,C1,2026-01-01,2026-01-31,100.00,USD\n")
    api.load("payments", PAYMENT_HEAD + "P1,C1,2026-02-01,100.00,r1,,,\n")
    batch = api.load("payments", PAYMENT_HEAD + "P1,C1,2026-02-01,100.00,r1,I1,100.00,2026-02-09\n")
    assert batch["accepted_rows"] == 1
    assert outstanding(api) == "0.00"
    with workspace.new_session(1) as session:
        assert session.scalar(select(func.count(Payment.id))) == 1


def test_payment_moved_to_another_invoice_is_a_conflict(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load("payments", PAYMENT_HEAD + "P1,C1,2026-02-01,100.00,r1,I1,100.00,\n")
    batch = api.upload("payments", PAYMENT_HEAD + "P1,C1,2026-02-01,100.00,r1,I2,100.00,\n")
    assert statuses(api, batch) == ["conflict"]
    batch = api.upload("payments", PAYMENT_HEAD + "P1,C1,2026-02-01,250.00,r1,I1,100.00,\n")
    assert statuses(api, batch) == ["conflict"]


def test_uncertain_references_are_not_matched(sample_api: Api) -> None:
    batch = sample_api.upload(
        "payments",
        PAYMENT_HEAD
        + "P1,C-1005,2026-12-20,5.00,a,INV-2008,5.00,\n"  # Two invoices have this number.
        + "P2,C-1001,2026-12-20,5.00,b,INV-2003,5.00,\n"  # Another customer's invoice.
        + "P3,C-1001,2026-12-20,5.00,c,NOPE,5.00,\n"
        + "P4,C-1006,2026-12-20,5.00,d,INV-2009,5.00,\n",  # A CAD invoice, a USD payment.
    )
    assert [codes(row) - {"currency_assumed"} for row in sample_api.rows(batch)] == [
        {"ambiguous_invoice_number"},
        {"invoice_of_other_customer"},
        {"invoice_not_found"},
        {"currency_mismatch"},
    ]


def test_mapping_and_date_format_can_be_corrected(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    text = "Ref,Client,Raised,Terms end,Value\nI1,C1,01/02/2026,02/03/2026,10.00\n"
    batch = api.upload("invoices", text)
    assert "column_not_mapped" in {notice["code"] for notice in batch["notices"]}
    assert batch["accepted_rows"] == 0
    mapping = {
        "invoice_number": "Ref",
        "customer_id": "Client",
        "invoice_date": "Raised",
        "due_date": "Terms end",
        "amount": "Value",
    }

    def remap(date_format: str) -> dict:
        body = {"mapping": mapping, "date_format": date_format}
        return api.request("PUT", f"/imports/{batch['id']}/mapping", json=body)

    assert remap("YYYY-MM-DD")["rejected_rows"] == 1
    assert remap("DD/MM/YYYY")["accepted_rows"] == 1
    api.commit(batch)
    (invoice,) = api.get("/receivables/invoices")["rows"]
    assert (invoice["issued_on"], invoice["due_on"]) == ("2026-02-01", "2026-03-02")


def test_common_header_names_are_recognized(api: Api) -> None:
    batch = api.upload(
        "invoices", "Invoice No.,Customer Number,Date,Due,Total\nI1,C1,2026-01-01,,5\n"
    )
    assert batch["mapping"] == {
        "invoice_number": "Invoice No.",
        "customer_id": "Customer Number",
        "invoice_date": "Date",
        "due_date": "Due",
        "amount": "Total",
        "currency": None,
        "memo": None,
        "void_date": None,
    }
    assert "currency_assumed" in {notice["code"] for notice in batch["notices"]}


def test_unreadable_files_are_refused(api: Api) -> None:
    def code(content: bytes) -> str:
        return api.upload("customers", content, expect=422)["error"]["code"]

    assert code(b"") == "empty_file"
    assert code(b"PK\x03\x04workbook") == "not_csv"
    assert code(b"a,b\x00\n1,2\n") == "not_csv"
    assert code(b"just one column\nvalue\n") == "no_columns"
    assert code(b"customer_id,Customer_ID\n1,2\n") == "duplicate_header"
    assert code(b"customer_id,customer_name\n") == "no_rows"
    assert code(b'customer_id,customer_name\n1,"open\n') == "malformed_csv"


def test_spreadsheet_encodings(api: Api) -> None:
    text = "customer_id,customer_name\nC1,Café Zoë\n"
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        (row,) = api.rows(api.upload("customers", text.encode(encoding)))
        assert row["raw"] == {"customer_id": "C1", "customer_name": "Café Zoë"}


def test_stale_preview_is_not_committed(api: Api) -> None:
    preview = api.upload("customers", CUSTOMERS)
    api.load("customers", "customer_id,customer_name\nC1,Acme\n")
    assert api.commit(preview, expect=409)["error"]["code"] == "preview_outdated"
    updated = api.get(f"/imports/{preview['id']}")
    assert (updated["status"], updated["already_imported_rows"]) == ("previewed", 1)
    api.commit(updated)


def test_a_failed_commit_leaves_nothing_behind(api: Api, workspace: Workspace, monkeypatch) -> None:
    api.load("customers", CUSTOMERS)
    batch = api.upload("invoices", INVOICE_HEAD + "I1,C1,2026-01-01,2026-01-31,10.00,USD\n")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("detection failed after the records were written")

    monkeypatch.setattr("app.modules.imports.service.run_detection", fail)
    with pytest.raises(RuntimeError):
        api.commit(batch)
    with workspace.new_session(1) as session:
        assert session.scalar(select(func.count(Invoice.id))) == 0
        row = session.scalars(
            select(SourceRecord).where(SourceRecord.batch_id == batch["id"])
        ).one()
        assert row.entity_id is None
    assert api.get(f"/imports/{batch['id']}")["status"] == "previewed"


def test_discarded_preview_can_not_be_committed(api: Api) -> None:
    batch = api.upload("customers", CUSTOMERS)
    assert api.post(f"/imports/{batch['id']}/discard")["status"] == "discarded"
    api.commit(batch, expect=409)


def test_example_files_can_be_downloaded(api: Api, workspace: Workspace) -> None:
    for template in api.get("/import-templates"):
        url = f"/api/import-templates/{template['record_type']}/example.csv"
        header = workspace.client.get(url).text.splitlines()[0].split(",")
        assert header == [column["name"] for column in template["columns"]]
