"""Corrections: proposed by a file, accepted by a person, and never silent."""

import pytest
from sqlalchemy import func, select, update

from app.errors import ImmutableRecordError
from app.models import Allocation, Invoice, Payment, RecordCorrection
from tests.conftest import SAMPLES, Api, Workspace
from tests.test_imports import codes, statuses

CUSTOMERS = "customer_id,customer_name\nC1,Acme\nC2,Bolt\n"
INVOICES = "invoice_number,customer_id,invoice_date,due_date,amount,currency,memo,void_date\n"
PAYMENTS = (
    "payment_id,customer_id,payment_date,payment_amount,currency,reference,"
    "invoice_number,applied_amount,applied_date,reversal_date\n"
)
CREDITS = (
    "credit_id,customer_id,credit_date,credit_amount,reason,"
    "invoice_number,applied_amount,applied_date,void_date\n"
)
I1 = "I1,C1,2026-10-01,2026-10-31,100.00,USD,,\n"
I2 = "I2,C1,2026-10-01,2026-10-31,60.00,USD,,\n"
P1_ON_I1 = "P1,C1,2026-11-10,100.00,USD,r1,I1,100.00,,\n"


@pytest.fixture
def books(api: Api) -> Api:
    api.load("customers", CUSTOMERS)
    api.load("invoices", INVOICES + I1 + I2)
    return api


def totals(api: Api, as_of: str = "2026-12-31") -> dict[str, str]:
    found = api.get("/receivables/summary", as_of=as_of)["currencies"]
    if not found:
        return {}
    assert all(c["difference"] == "0.00" for c in found)
    (total,) = found
    names = ("outstanding", "unapplied_payments", "unapplied_credits", "over_applied", "net")
    return {name: total[name] for name in names if total[name] != "0.00"}


def invoice(api: Api, number: str) -> dict:
    rows = api.get("/receivables/invoices", view="all", q=number)["rows"]
    (row,) = [r for r in rows if r["number"] == number]
    return api.get(f"/invoices/{row['id']}")


def history(api: Api, kind: str, record_id: int) -> list[dict]:
    return api.get(f"/records/{kind}/{record_id}/corrections")


def changes(proposal: dict) -> dict[str, tuple]:
    return {c["label"]: (c["before"], c["after"]) for c in proposal["changes"]}


def test_nothing_changes_without_acceptance(books: Api) -> None:
    before = totals(books)
    batch = books.upload("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n")
    (row,) = books.rows(batch)
    assert (row["status"], codes(row)) == ("conflict", {"conflicts_with_existing"})
    (proposal,) = books.proposals(batch)
    assert changes(proposal) == {"Amount": ("USD 100.00", "USD 130.00")}
    assert proposal["affects_from"] == "2026-10-01"
    assert totals(books) == before
    # Importing the file alone has nothing to do, and still changes nothing.
    assert books.commit(batch, expect=400)["error"]["code"] == "nothing_to_import"
    assert totals(books) == before


def test_accepted_invoice_correction_is_the_only_version_that_counts(books: Api) -> None:
    done = books.correct("invoices", INVOICES + "I1,C1,2026-10-01,2026-11-30,130.00,USD,,\n")
    assert (done["corrected_rows"], done["conflict_rows"], done["status"]) == (1, 0, "committed")
    assert totals(books) == {"outstanding": "190.00", "net": "190.00"}
    now = invoice(books, "I1")
    assert (now["version"], now["due_on"], now["position"]["amount"]) == (2, "2026-11-30", "130.00")

    (correction,) = history(books, "invoice", now["position"]["id"])
    assert (correction["from_version"], correction["to_version"]) == (1, 2)
    assert (correction["accepted_by"], correction["reason"]) == ("Ada", "Fixed in the source.")
    assert (correction["before"]["amount"], correction["after"]["amount"]) == ("100.00", "130.00")
    # Both source rows are still there, exactly as uploaded.
    old = books.get(f"/source-records/{correction['previous_source_record_id']}")
    new = books.get(f"/source-records/{correction['source_record_id']}")
    assert (old["raw"]["amount"], new["raw"]["amount"]) == ("100.00", "130.00")
    assert new["status"] == "corrected"
    (issue,) = new["issues"]
    assert issue["severity"] == "info"
    assert issue["message"].endswith("in the file. Accepted as a correction.")
    assert now["source_record_id"] == new["id"]

    event = next(e for e in books.get("/audit") if e["action"] == "record.corrected")
    assert event["actor"] == "Ada"
    assert "USD 100.00 to USD 130.00" in event["summary"]
    assert event["details"]["reason"] == "Fixed in the source."


def test_repeated_and_older_files_after_a_correction(books: Api, workspace: Workspace) -> None:
    corrected = "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n"
    books.correct("invoices", INVOICES + corrected)
    after = totals(books)

    # The corrected row again, next to a new one: known, and not imported twice.
    batch = books.load(
        "invoices", INVOICES + corrected + "I3,C2,2026-12-01,2027-01-31,1.00,USD,,\n"
    )
    assert (batch["already_imported_rows"], batch["accepted_rows"]) == (1, 1)

    # An export from before the correction neither undoes it nor adds a second invoice.
    old = books.upload("invoices", INVOICES + I1 + I2 + "I4,C2,2026-12-01,2027-01-31,1.00,USD,,\n")
    assert statuses(books, old) == ["conflict", "already_imported", "accepted"]
    (proposal,) = books.proposals(old)
    assert "from before a correction" in proposal["cautions"][0]
    books.commit(old)
    assert invoice(books, "I1")["version"] == 2
    assert totals(books)["outstanding"] == "192.00"
    assert after["outstanding"] == "190.00"
    with workspace.new_session(1) as session:
        assert session.scalar(select(func.count(Invoice.id)).where(Invoice.number == "I1")) == 1


def test_old_version_next_to_the_corrected_one_is_not_a_second_invoice(books: Api) -> None:
    corrected = "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n"
    books.correct("invoices", INVOICES + corrected)
    batch = books.upload("invoices", INVOICES + corrected + I1)
    assert statuses(books, batch) == ["already_imported", "conflict"]
    assert codes(books.rows(batch)[1]) == {"conflict_not_correctable"}
    assert books.proposals(batch) == []


def test_correction_can_be_accepted_after_the_import(books: Api) -> None:
    batch = books.load(
        "invoices",
        INVOICES
        + "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\nI3,C2,2026-12-01,2027-01-31,5.00,USD,,\n",
    )
    assert (batch["accepted_rows"], batch["conflict_rows"]) == (1, 1)
    assert totals(books)["outstanding"] == "165.00"
    (proposal,) = books.proposals(batch)
    body = {
        "corrections": [{"key": proposal["key"], "digest": proposal["digest"]}],
        "reason": "Confirmed with the customer.",
    }
    done = books.post(f"/imports/{batch['id']}/corrections", body)
    assert (done["corrected_rows"], done["conflict_rows"]) == (1, 0)
    assert totals(books)["outstanding"] == "195.00"
    # The same acceptance again finds nothing to do, and doesn't run twice.
    again = books.post(f"/imports/{batch['id']}/corrections", body, 409)
    assert again["error"]["code"] == "preview_outdated"
    assert invoice(books, "I1")["version"] == 2


def test_acceptance_covers_only_what_was_shown(books: Api) -> None:
    first = books.upload("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n")
    shown = books.proposals(first)
    books.correct("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,140.00,USD,,\n")
    # The invoice is another version now, so the change that Ada saw doesn't exist any more.
    assert books.commit(first, 409, accept=shown)["error"]["code"] == "preview_outdated"
    assert invoice(books, "I1")["position"]["amount"] == "140.00"
    forged = [{**shown[0], "digest": "0" * 64}]
    assert books.commit(first, 409, accept=forged)["error"]["code"] == "preview_outdated"

    no_reason = {"corrections": [{"key": "invoice:1", "digest": "x"}], "reason": "  "}
    books.post(f"/imports/{first['id']}/commit", no_reason, 422)


def test_a_changed_warning_makes_a_preview_outdated(books: Api) -> None:
    preview = books.upload("payments", PAYMENTS + "P9,C1,2026-11-01,70.00,USD,y,I9,70.00,,\n")
    assert codes(books.rows(preview)[0]) == {"invoice_not_found"}
    books.load("invoices", INVOICES + "I9,C1,2026-10-01,2026-10-31,70.00,USD,,\n")
    assert books.commit(preview, 409)["error"]["code"] == "preview_outdated"
    assert codes(books.rows(preview)[0]) == set()
    books.commit(preview)


def test_preview_of_the_effect_is_what_happens(books: Api) -> None:
    books.load("payments", PAYMENTS + P1_ON_I1)
    batch = books.upload("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,80.00,USD,,\n")
    keys = [p["key"] for p in books.proposals(batch)]
    before = totals(books)
    preview = books.post(f"/imports/{batch['id']}/corrections/preview", {"keys": keys})
    assert totals(books) == before  # A preview changes nothing.
    assert books.proposals(batch)[0]["from_version"] == 1
    (effect,) = preview["effects"]
    assert effect["before"]["net"] == "60.00"
    assert effect["after"] | {"overdue": ""} == {
        "outstanding": "60.00",
        "overdue": "",
        "unapplied": "0.00",
        "over_applied": "20.00",
        "net": "40.00",
    }
    books.commit(batch, accept=books.proposals(batch))
    assert totals(books) == {"outstanding": "60.00", "over_applied": "20.00", "net": "40.00"}


def test_backdated_correction_restates_earlier_dates(books: Api) -> None:
    assert totals(books, "2026-10-15")["outstanding"] == "160.00"
    books.correct("invoices", INVOICES + "I1,C1,2026-10-10,2026-10-31,130.00,USD,,\n")
    assert totals(books, "2026-10-05")["outstanding"] == "60.00"  # It isn't issued yet.
    assert totals(books, "2026-10-15")["outstanding"] == "190.00"


def test_sample_corrections_give_the_balances_worked_out_by_hand(sample_api: Api) -> None:
    """The figures are in samples/README.md."""
    report = (SAMPLES / "aging-summary.csv").read_bytes()
    first = sample_api.reconcile(report, aged_by="due_date")
    sample_api.correct("invoices", (SAMPLES / "invoices-corrected.csv").read_bytes())
    sample_api.correct("payments", (SAMPLES / "payments-corrected.csv").read_bytes())
    found = sample_api.get("/receivables/summary", as_of="2026-12-31")["currencies"]
    usd = next(c for c in found if c["currency"] == "USD")
    names = ("outstanding", "unapplied_payments", "unapplied_credits", "net", "difference")
    assert [usd[name] for name in names] == ["11305.75", "850.00", "75.00", "10380.75", "0.00"]
    assert {b["bucket"]: b["amount"] for b in usd["buckets"]} == {
        "current": "2800.00",
        "days_1_30": "1830.50",
        "days_31_60": "675.25",
        "days_61_90": "3000.00",
        "days_over_90": "3000.00",
        "no_due_date": "0.00",
    }
    again = sample_api.post(
        f"/reconciliation/reports/{first['report']['id']}/comparisons", expect=201
    )
    lines = {line["customer_code"]: line["status"] for line in again["lines"]}
    assert (lines["C-1002"], lines["C-1001"]) == ("matched", "different")


# --- Voids and reversals ---------------------------------------------------------------------


def test_voided_invoice_counts_until_the_void_date(books: Api) -> None:
    books.load("payments", PAYMENTS + P1_ON_I1)
    books.correct("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,100.00,USD,,2026-12-01\n")
    assert totals(books, "2026-11-09")["outstanding"] == "160.00"
    assert totals(books, "2026-11-30") == {"outstanding": "60.00", "net": "60.00"}
    # From that day, the money that paid it belongs to no invoice.
    assert totals(books, "2026-12-01") == {
        "outstanding": "60.00", "unapplied_payments": "100.00", "net": "-40.00",
    }  # fmt: skip
    # It is no longer listed, and its page still opens.
    assert books.get("/receivables/invoices", view="all", q="I1")["rows"] == []
    invoice_id = books.get("/receivables/invoices", view="all", q="I1", as_of="2026-11-30")
    detail = books.get(f"/invoices/{invoice_id['rows'][0]['id']}")
    assert (detail["position"], detail["reversed_on"]) == (None, "2026-12-01")


def test_reversed_payment_reopens_its_invoice(books: Api) -> None:
    books.load("payments", PAYMENTS + P1_ON_I1)
    assert totals(books) == {"outstanding": "60.00", "net": "60.00"}
    books.correct("payments", PAYMENTS + "P1,C1,2026-11-10,100.00,USD,r1,I1,100.00,,2026-11-20\n")
    assert totals(books, "2026-11-19")["outstanding"] == "60.00"  # The report of that day.
    assert totals(books, "2026-11-20")["outstanding"] == "160.00"
    # The same reversal again is known.
    again = books.upload(
        "payments",
        PAYMENTS
        + "P1,C1,2026-11-10,100.00,USD,r1,I1,100.00,,2026-11-20\n"
        + "P2,C1,2026-11-11,1.00,USD,r2,,,,\n",
    )
    assert statuses(books, again) == ["already_imported", "accepted"]


def test_new_record_can_arrive_already_reversed(books: Api) -> None:
    books.load("payments", PAYMENTS + "P1,C1,2026-11-10,100.00,USD,r1,I1,100.00,,2026-11-10\n")
    assert totals(books, "2026-11-10")["outstanding"] == "160.00"  # It never counted.
    bad = books.upload("payments", PAYMENTS + "P2,C1,2026-11-10,1.00,USD,r1,,,,2026-11-09\n")
    assert codes(books.rows(bad)[0]) == {"reversed_before_start"}


def test_voiding_one_of_two_copies_frees_the_other(api: Api) -> None:
    row = "I1,C1,2026-10-01,2026-10-31,100.00,USD,,"
    api.load("customers", CUSTOMERS)
    api.load("invoices", INVOICES + f"{row}\n{row}\n")
    api.load("payments", PAYMENTS + "P1,C1,2026-11-10,100.00,USD,r1,I1,100.00,,\n")
    assert totals(api) == {
        "outstanding": "200.00", "unapplied_payments": "100.00", "net": "100.00",
    }  # fmt: skip
    batch = api.upload("invoices", INVOICES + f"{row}\n{row}2026-10-01\n")
    assert statuses(api, batch) == ["already_imported", "conflict"]
    proposals = api.proposals(batch)
    effect = api.post(
        f"/imports/{batch['id']}/corrections/preview", {"keys": [proposals[0]["key"]]}
    )
    # The payment named I1 all along, and now only one valid invoice has that number.
    assert effect["references_matched"] == 1
    api.commit(batch, accept=proposals)
    assert totals(api) == {}
    # In whichever order the rows come next time, nothing is left to do.
    again = api.upload("invoices", INVOICES + f"{row}2026-10-01\n{row}\n")
    assert statuses(api, again) == ["already_imported", "already_imported"]


def test_number_of_a_voided_invoice_can_be_used_again(books: Api) -> None:
    books.correct("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,100.00,USD,,2026-11-01\n")
    batch = books.load("invoices", INVOICES + "I1,C1,2026-11-05,2026-12-05,90.00,USD,,\n")
    assert codes(books.rows(batch)[0]) == {"number_of_voided_invoice"}
    assert totals(books)["outstanding"] == "150.00"
    # The original row still names the voided one.
    old = books.upload("invoices", INVOICES + I1 + I2)
    assert statuses(books, old) == ["conflict", "already_imported"]
    (proposal,) = books.proposals(old)
    assert changes(proposal) == {"Void date": ("2026-11-01", None)}
    # A payment for that number goes to the valid invoice.
    books.load("payments", PAYMENTS + "P1,C1,2026-12-06,90.00,USD,r1,I1,90.00,,\n")
    assert totals(books) == {"outstanding": "60.00", "net": "60.00"}


def test_a_file_without_a_void_column_says_nothing_about_voids(books: Api) -> None:
    books.correct("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,100.00,USD,,2026-11-01\n")
    head = "invoice_number,customer_id,invoice_date,due_date,amount\n"
    batch = books.upload(
        "invoices",
        head + "I1,C1,2026-10-01,2026-10-31,100.00\nI5,C2,2026-10-01,2026-10-31,1.00\n",
    )
    assert statuses(books, batch) == ["already_imported", "accepted"]
    unclear = books.upload("invoices", head + "I1,C1,2026-10-01,2026-10-31,95.00\n")
    assert codes(books.rows(unclear)[0]) == {"conflict_not_correctable"}


# --- Payments and credits --------------------------------------------------------------------


def test_reallocated_payment_moves_once(books: Api, workspace: Workspace) -> None:
    books.load("payments", PAYMENTS + "P1,C1,2026-11-10,60.00,USD,r1,I1,60.00,,\n")
    moved = "P1,C1,2026-11-10,60.00,USD,r1,I2,60.00,,\n"
    batch = books.upload("payments", PAYMENTS + moved)
    (proposal,) = books.proposals(batch)
    assert changes(proposal) == {
        "Applied to": ("I1 for USD 60.00 on 2026-11-10", "I2 for USD 60.00 on 2026-11-10")
    }
    assert proposal["cautions"]
    books.commit(batch, accept=[proposal])
    assert (invoice(books, "I1")["position"]["paid"], invoice(books, "I2")["position"]["paid"]) == (
        "0.00",
        "60.00",
    )
    assert totals(books) == {"outstanding": "100.00", "net": "100.00"}
    with workspace.new_session(1) as session:
        lines = session.execute(
            select(Allocation.invoice_reference, Allocation.retired_by_id.is_not(None))
        ).all()
        assert sorted(tuple(line) for line in lines) == [("I1", True), ("I2", False)]
        assert session.scalar(select(func.count(Payment.id))) == 1

    # The file from before the move doesn't quietly put the removed line back.
    old = books.upload(
        "payments",
        PAYMENTS + "P1,C1,2026-11-10,60.00,USD,r1,I1,60.00,,\nP2,C2,2026-11-10,5.00,USD,r2,,,,\n",
    )
    assert statuses(books, old) == ["conflict", "accepted"]
    books.commit(old)
    assert invoice(books, "I1")["position"]["paid"] == "0.00"


def test_removed_application_is_reported_and_not_put_back(books: Api) -> None:
    both = "P1,C1,2026-11-10,160.00,USD,r1,I1,100.00,,\nP1,C1,2026-11-10,160.00,USD,r1,I2,60.00,,\n"
    one = "P1,C1,2026-11-10,160.00,USD,r1,I1,100.00,,\n"
    books.load("payments", PAYMENTS + both)
    batch = books.upload("payments", PAYMENTS + one)
    assert statuses(books, batch) == ["conflict"]
    assert totals(books) == {}
    books.commit(batch, accept=books.proposals(batch))
    assert totals(books) == {
        "outstanding": "60.00", "unapplied_payments": "60.00",
    }  # fmt: skip
    # Before versions existed, this file would have looked like a new application.
    old = books.upload("payments", PAYMENTS + both + "P3,C2,2026-11-10,5.00,USD,r,,,,\n")
    assert statuses(books, old) == ["conflict", "conflict", "accepted"]


def test_payment_correction_changes_amount_date_and_customer(books: Api) -> None:
    books.load("payments", PAYMENTS + P1_ON_I1)
    books.load("invoices", INVOICES + "J1,C2,2026-10-01,2026-10-31,90.00,USD,,\n")
    batch = books.correct("payments", PAYMENTS + "P1,C2,2026-11-12,90.00,USD,r1,J1,90.00,,\n")
    assert batch["corrected_rows"] == 1
    assert totals(books) == {"outstanding": "160.00", "net": "160.00"}
    assert invoice(books, "J1")["position"]["outstanding"] == "0.00"
    row = books.get("/receivables/settlements", kind="payment")["rows"][0]
    assert (row["customer_name"], row["amount"], row["dated_on"]) == ("Bolt", "90.00", "2026-11-12")
    detail = books.get(f"/settlements/payment/{row['id']}")
    assert detail["version"] == 2
    (correction,) = history(books, "payment", row["id"])
    assert correction["before"]["applied"][0]["invoice"] == "I1"
    assert {c["label"] for c in correction["changes"]} == {
        "Customer", "Date", "Amount", "Applied to",
    }  # fmt: skip


def test_credit_change_and_void(books: Api) -> None:
    books.load("credits", CREDITS + "CR1,C1,2026-11-01,40.00,Damaged,I1,40.00,,\n")
    assert totals(books)["outstanding"] == "120.00"
    books.correct("credits", CREDITS + "CR1,C1,2026-11-01,25.00,Damaged,I1,25.00,,\n")
    assert totals(books)["outstanding"] == "135.00"
    books.correct("credits", CREDITS + "CR1,C1,2026-11-01,25.00,Damaged,I1,25.00,,2026-12-01\n")
    assert totals(books)["outstanding"] == "160.00"
    assert totals(books, "2026-11-30")["outstanding"] == "135.00"


def test_changed_reference_is_a_correction_that_moves_no_balance(books: Api) -> None:
    books.load("payments", PAYMENTS + "P1,C1,2026-11-10,100.00,USD,,I1,100.00,,\n")
    batch = books.upload("payments", PAYMENTS + P1_ON_I1)
    (proposal,) = books.proposals(batch)
    assert changes(proposal) == {"Reference": (None, "r1")}
    assert proposal["affects_from"] is None
    # Without that column, the file says nothing about references.
    short = PAYMENTS.replace(",reference", "")
    quiet = books.upload("payments", short + "P1,C1,2026-11-10,100.00,USD,I1,100.00,,\n")
    assert statuses(books, quiet) == ["already_imported"]


def test_rows_of_one_payment_must_agree_on_the_reference(books: Api) -> None:
    batch = books.upload(
        "payments",
        PAYMENTS
        + "P1,C1,2026-11-10,160.00,USD,r1,I1,100.00,,\nP1,C1,2026-11-10,160.00,USD,r2,I2,60.00,,\n",
    )
    assert codes(books.rows(batch)[0]) == {"inconsistent_rows"}


# --- What can't be corrected -----------------------------------------------------------------


def test_unsafe_corrections_are_refused_with_the_reason(books: Api) -> None:
    def refused(record_type: str, content: str) -> str:
        batch = books.upload(record_type, content)
        assert books.proposals(batch) == []
        assert books.commit(batch, 400)["error"]["code"] == "nothing_to_import"
        (issue,) = [
            i for i in books.rows(batch)[0]["issues"] if i["code"] == "conflict_not_correctable"
        ]
        return issue["message"]

    before = totals(books)
    currency = refused("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,100.00,CAD,,\n")
    assert "change of currency" in currency
    no_column = "invoice_number,customer_id,invoice_date,amount\nI1,C1,2026-10-01,120.00\n"
    assert "no due date column" in refused("invoices", no_column)
    two = "I1,C1,2026-10-01,2026-10-31,110.00,USD,,\nI1,C1,2026-10-01,2026-10-31,120.00,USD,,\n"
    assert "isn't certain which one changed" in refused("invoices", INVOICES + two)
    assert "can't be corrected" in refused("customers", "customer_id,customer_name\nC1,Acme Ltd\n")
    books.load("payments", PAYMENTS + P1_ON_I1)
    no_lines = "payment_id,customer_id,payment_date,payment_amount\nP1,C2,2026-11-10,100.00\n"
    assert "doesn't say what it is applied to" in refused("payments", no_lines)
    assert before["outstanding"] == "160.00"
    assert totals(books) == {"outstanding": "60.00", "net": "60.00"}


def test_invoice_number_of_another_customer_is_pointed_out(books: Api) -> None:
    batch = books.upload("invoices", INVOICES + "I1,C2,2026-10-01,2026-10-31,100.00,USD,,\n")
    assert codes(books.rows(batch)[0]) == {"number_of_other_customer"}


def test_ids_that_differ_only_in_case_are_pointed_out(books: Api) -> None:
    books.load("payments", PAYMENTS + P1_ON_I1)
    batch = books.upload("payments", PAYMENTS + "p1,C1,2026-11-10,100.00,USD,r1,,,,\n")
    assert "similar_id" in codes(books.rows(batch)[0])
    batch = books.upload("customers", "customer_id,customer_name\nc1,Acme\n")
    assert codes(books.rows(batch)[0]) == {"similar_id"}


# --- Guards ----------------------------------------------------------------------------------


def test_a_failed_correction_leaves_nothing_behind(
    books: Api, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = totals(books)
    batch = books.upload("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the check failed after the correction was written")

    monkeypatch.setattr("app.modules.imports.service.run_detection", fail)
    with pytest.raises(RuntimeError):
        books.commit(batch, accept=books.proposals(batch))
    assert totals(books) == before
    with workspace.new_session(1) as session:
        assert session.scalar(select(func.count(RecordCorrection.id))) == 0
        assert set(session.scalars(select(Invoice.version))) == {1}


def test_only_a_stored_correction_can_change_a_record(books: Api, workspace: Workspace) -> None:
    books.correct("invoices", INVOICES + "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n")
    with workspace.new_session(1) as session:
        record = session.scalars(select(Invoice).where(Invoice.number == "I1")).one()
        record.amount_minor = 1
        with pytest.raises(ImmutableRecordError):
            session.flush()
    with workspace.new_session(1) as session:
        other = session.scalars(select(Invoice).where(Invoice.number == "I2")).one()
        known = session.scalars(select(RecordCorrection)).one()
        # A correction of one record doesn't open another, and never opens every field.
        fields = {
            c.key: getattr(known, c.key)
            for c in RecordCorrection.__table__.columns
            if c.key not in ("id", "created_at")
        }
        session.add(RecordCorrection(**fields | {"from_version": 2, "to_version": 3}))
        other.amount_minor = 1
        with pytest.raises(ImmutableRecordError):
            session.flush()
    with workspace.new_session(1) as session:
        record = session.scalars(select(Invoice).where(Invoice.number == "I1")).one()
        session.add(RecordCorrection(**fields | {"from_version": 2, "to_version": 3}))
        record.version = 3
        record.currency = "CAD"
        with pytest.raises(ImmutableRecordError):
            session.flush()
    with workspace.new_session(1) as session, pytest.raises(ImmutableRecordError):
        session.execute(update(RecordCorrection).values(reason="Rewritten"))


def test_corrections_stay_in_their_organization(books: Api, api_b: Api) -> None:
    api_b.load("customers", CUSTOMERS)
    api_b.load("invoices", INVOICES + I1)
    content = INVOICES + "I1,C1,2026-10-01,2026-10-31,130.00,USD,,\n"
    batch = books.upload("invoices", content)
    api_b.get(f"/imports/{batch['id']}/corrections", 404)
    api_b.post(f"/imports/{batch['id']}/corrections/preview", {"keys": ["invoice:1"]}, 404)
    shown = books.proposals(batch)
    api_b.commit(batch, 404, accept=shown)
    books.commit(batch, accept=shown)
    assert totals(api_b)["outstanding"] == "100.00"
    api_b.get(f"/records/invoice/{shown[0]['record']['id']}/corrections", 404)
    assert not any(e["action"] == "record.corrected" for e in api_b.get("/audit"))
