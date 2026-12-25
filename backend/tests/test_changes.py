"""What changed since a check: new, returned, continuing or gone, and because of what."""

from decimal import Decimal

import pytest

from tests.conftest import Api, Workspace

CUSTOMERS = "customer_id,customer_name\nC1,Acme\nC2,Bolt\n"
INVOICES = "invoice_number,customer_id,invoice_date,due_date,amount\n"
PAYMENTS = (
    "payment_id,customer_id,payment_date,payment_amount,reference,"
    "invoice_number,applied_amount,reversal_date\n"
)


def books(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load(
        "invoices",
        INVOICES
        + "I1,C1,2026-11-01,2026-12-01,100.00\n"  # 30 days overdue on 31 December.
        + "I2,C1,2026-11-01,2027-01-05,200.00\n"  # Not due yet.
        + "I3,C2,2026-10-01,2026-10-31,300.00\n",
    )


def review(api: Api) -> dict:
    latest = api.get("/changes")["latest"]
    return api.post("/review-checkpoints", {"run_id": latest["id"]}, 201)


def items(comparison: dict) -> dict[str, dict]:
    """By the number of the first record, for findings of one rule per record."""
    return {i["records"][0]["label"]: i for i in comparison["items"]}


def since_review(api: Api) -> dict:
    return api.get("/changes")["comparison"]


def total(comparison: dict, name: str = "outstanding") -> dict:
    return next(t for t in comparison["totals"] if t["name"] == name)


def test_before_the_first_review_there_is_nothing_to_compare(api: Api) -> None:
    empty = api.get("/changes")
    assert (empty["checkpoint"], empty["latest"], empty["comparison"]) == (None, None, None)
    api.post("/review-checkpoints", {"run_id": 1}, 400)
    books(api)
    assert api.get("/changes")["comparison"] is None
    review(api)
    comparison = since_review(api)
    assert {i["kind"] for i in comparison["items"]} == {"continuing"}
    assert {i["cause"] for i in comparison["items"]} == {None}
    assert not comparison["records_changed"] and not comparison["date_changed"]


def test_changes_from_new_records_only(api: Api) -> None:
    books(api)
    review(api)
    api.load("invoices", INVOICES + "I4,C2,2026-11-01,2026-12-01,40.00\n")
    api.load(
        "payments",
        PAYMENTS + "P1,C1,2026-12-30,100.00,r,I1,100.00,\nP2,C2,2026-12-30,120.00,s,I3,120.00,\n",
    )
    found = since_review(api)
    assert (found["records_changed"], found["date_changed"], found["separable"]) == (
        True, False, True,
    )  # fmt: skip
    by_record = items(found)
    assert (by_record["I4"]["kind"], by_record["I4"]["cause"]) == ("new", "records")
    # Paid, so it isn't found any more. But nobody has concluded that, so it's still open.
    gone = by_record["I1"]
    assert (gone["kind"], gone["cause"], gone["status"]) == (
        "no_longer_detected", "records", "open",
    )  # fmt: skip
    less = by_record["I3"]
    assert (less["kind"], less["amount_before"], less["amount_after"], less["amount_change"]) == (
        "continuing", "300.00", "180.00", "-120.00",
    )  # fmt: skip
    assert [i["filename"] for i in found["imports"]] == ["test.csv", "test.csv"]
    outstanding = total(found)
    assert (outstanding["change"], outstanding["due_to_records"], outstanding["due_to_date"]) == (
        "-180.00", "-180.00", "0.00",
    )  # fmt: skip


def test_changes_from_the_date_only(api: Api, workspace: Workspace) -> None:
    books(api)
    review(api)
    workspace.set_today("2027-01-10")
    api.post("/exceptions/run", {})
    found = since_review(api)
    assert (found["records_changed"], found["date_changed"], found["imports"]) == (False, True, [])
    by_record = items(found)
    assert (by_record["I2"]["kind"], by_record["I2"]["cause"]) == ("new", "date")
    older = by_record["I1"]  # From 30 to 40 days overdue: the next aging bucket.
    assert (older["severity_before"], older["severity_after"], older["severity_raised"]) == (
        "low", "medium", True,
    )  # fmt: skip
    assert (older["cause"], older["amount_change"]) == ("date", "0.00")
    overdue = total(found, "overdue")
    assert (overdue["due_to_records"], overdue["due_to_date"]) == ("0.00", "200.00")
    assert total(found)["change"] == "0.00"


def test_date_and_records_are_told_apart_when_both_change(api: Api, workspace: Workspace) -> None:
    books(api)
    review(api)
    workspace.set_today("2027-01-10")
    api.load("invoices", INVOICES + "I4,C2,2026-11-01,2026-12-20,40.00\n")
    api.load("payments", PAYMENTS + "P1,C1,2026-12-30,30.00,r,I1,30.00,\n")
    found = since_review(api)
    assert found["records_changed"] and found["date_changed"] and found["separable"]
    causes = {label: item["cause"] for label, item in items(found).items()}
    assert causes == {"I1": "both", "I2": "date", "I3": None, "I4": "records"}
    for change in found["totals"]:
        parts = Decimal(change["due_to_records"]) + Decimal(change["due_to_date"])
        assert parts == Decimal(change["change"])
    overdue = total(found, "overdue")
    assert (overdue["due_to_records"], overdue["due_to_date"]) == ("10.00", "200.00")


def test_new_invoice_dated_after_the_review_is_new_information(
    api: Api, workspace: Workspace
) -> None:
    books(api)
    review(api)
    workspace.set_today("2027-02-10")
    # Both exist only since the review. Neither would be there without an import.
    api.load("invoices", INVOICES + "I4,C2,2027-01-02,2027-01-20,40.00\n")
    api.load("payments", PAYMENTS + "P1,C1,2027-01-15,30.00,r,I1,30.00,\n")
    found = since_review(api)
    causes = {label: item["cause"] for label, item in items(found).items()}
    assert causes == {"I1": "both", "I2": "date", "I3": "date", "I4": "records"}
    outstanding = total(found)
    assert (outstanding["due_to_records"], outstanding["due_to_date"]) == ("10.00", "0.00")


def test_causes_are_known_for_any_two_checks_and_every_kind_of_change(
    api: Api, workspace: Workspace
) -> None:
    """The first check's records are rebuilt, whatever happened to them since."""
    twice = "D1,C2,2026-12-01,2027-01-31,70.00\n"
    books(api)
    api.load("invoices", INVOICES + twice * 2)
    api.load(
        "payments",
        PAYMENTS
        + "P1,C1,2026-12-05,150.00,r,I1,60.00,\nP1,C1,2026-12-05,150.00,r,I2,90.00,\n"
        + "P2,C2,2026-12-06,70.00,s,D1,70.00,\n"  # Two invoices have that number.
        + "P3,C2,2026-12-07,25.00,t,LATE,25.00,\n",  # No invoice has it yet.
    )
    first = api.get("/changes")["latest"]["id"]

    workspace.set_today("2027-01-10")
    void = INVOICES.replace("amount", "amount,void_date")
    api.load("invoices", INVOICES + "LATE,C2,2026-12-01,2027-01-31,25.00\n")
    api.correct("invoices", INVOICES + "I3,C2,2026-10-05,2026-12-20,310.00\n")
    api.correct("invoices", INVOICES + "I3,C2,2026-10-05,2026-12-25,320.00\n")
    api.correct("invoices", void + "D1,C2,2026-12-01,2027-01-31,70.00,\n"
                "D1,C2,2026-12-01,2027-01-31,70.00,2026-12-01\n")  # fmt: skip
    api.correct("payments", PAYMENTS + "P1,C1,2026-12-09,140.00,x,I1,100.00,\n")
    second = api.get("/changes")["latest"]["id"]
    workspace.set_today("2027-01-20")
    api.load("invoices", INVOICES + "I9,C2,2026-11-01,2026-12-20,50.00\n")

    found = api.get("/changes", start=first, end=second)["comparison"]
    assert found["separable"] and found["records_changed"] and found["date_changed"]
    assert len(found["corrections"]) == 4
    outstanding = total(found)
    assert Decimal(outstanding["due_to_date"]) == 0
    # LATE is paid at once, one D1 was never valid and the other is paid, I3 grew by 20.00,
    # and P1 pays 50.00 less of what I1 and I2 ask for.
    assert outstanding["due_to_records"] == "-70.00"
    causes = {(i["rule_id"], i["records"][0]["label"]): i["cause"] for i in found["items"]}
    assert causes[("AR-DUP-INV", "D1")] == "records"
    assert causes[("AR-OVERDUE", "I2")] == "both"  # Due by the date, and with more left to pay.


def test_what_cant_be_reproduced_is_called_unknown(
    api: Api, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    books(api)
    review(api)
    workspace.set_today("2027-01-10")
    api.load("invoices", INVOICES + "I4,C2,2026-11-01,2026-12-20,40.00\n")
    # As if a later version of the application had other rules.
    monkeypatch.setattr("app.modules.exceptions.changes.evaluate", lambda _ledger: [])
    found = since_review(api)
    assert not found["separable"]
    causes = {label: item["cause"] for label, item in items(found).items()}
    assert causes == {"I1": "unknown", "I2": "unknown", "I3": None, "I4": "unknown"}
    assert total(found)["due_to_records"] is None
    assert total(found)["change"] == "40.00"


def test_returned_and_reopened(api: Api) -> None:
    books(api)
    exception = items_by_label(api)["I1"]
    api.post(
        f"/exceptions/{exception}/status",
        {"status": "resolved", "outcome": "discrepancy_corrected", "note": "Paid."},
    )
    api.load("payments", PAYMENTS + "P1,C1,2026-12-05,100.00,r,I1,100.00,\n")
    review(api)
    api.correct("payments", PAYMENTS + "P1,C1,2026-12-05,100.00,r,I1,100.00,2026-12-20\n")
    found = since_review(api)
    back = items(found)["I1"]
    assert (back["kind"], back["cause"], back["was_reopened"], back["status"]) == (
        "returned", "records", True, "open",
    )  # fmt: skip
    assert back["recurrences"] == 1
    (correction,) = found["corrections"]
    assert (correction["record"]["label"], correction["accepted_by"]) == ("P1", "Ada")


def items_by_label(api: Api) -> dict[str, int]:
    return {e["records"][0]["label"]: e["id"] for e in api.get("/exceptions")["rows"]}


def test_decisions_since_the_review(api: Api) -> None:
    books(api)
    ids = items_by_label(api)
    api.post(f"/exceptions/{ids['I1']}/status", {"status": "investigating"})
    review(api)  # Ada knows about that one.
    accepted = {"status": "resolved", "outcome": "discrepancy_accepted", "note": "Agreed."}
    api.post(f"/exceptions/{ids['I3']}/status", accepted)
    found = since_review(api)
    (decision,) = found["decisions"]
    assert (decision["exception_id"], decision["to_status"], decision["actor"]) == (
        ids["I3"], "resolved", "Ada",
    )  # fmt: skip
    # Resolved by a person, and still found by the rule. Both facts are shown.
    still = items(found)["I3"]
    assert (still["kind"], still["status"]) == ("continuing", "resolved")


def test_a_check_for_another_date_can_be_compared(api: Api) -> None:
    books(api)
    october = api.post("/exceptions/run", {"as_of": "2026-11-15"})
    latest = api.get("/changes")["latest"]
    assert latest["id"] != october["id"]
    found = api.get("/changes", start=october["id"])["comparison"]
    assert found["date_changed"] and not found["records_changed"]
    assert items(found)["I1"]["cause"] == "date"


def test_everyone_has_their_own_review(api: Api, workspace: Workspace) -> None:
    books(api)
    review(api)
    ben = Api(workspace.client, workspace.ben, workspace.org_a)
    assert ben.get("/changes")["checkpoint"] is None
    cleo = Api(workspace.client, workspace.cleo, workspace.org_b)
    run = api.get("/changes")["latest"]["id"]
    assert cleo.get("/checks") == []
    cleo.post("/review-checkpoints", {"run_id": run}, 400)
    cleo.load("customers", CUSTOMERS)
    cleo.get("/changes", 404, start=run)


def test_a_review_covers_only_the_check_that_was_shown(api: Api) -> None:
    books(api)
    shown = api.get("/changes")["latest"]["id"]
    api.load("invoices", INVOICES + "I4,C2,2026-11-01,2026-12-20,40.00\n")
    refused = api.post("/review-checkpoints", {"run_id": shown}, 400)
    assert refused["error"]["code"] == "newer_check"


def test_the_order_of_checks_matters(api: Api) -> None:
    books(api)
    first = api.get("/changes")["latest"]["id"]
    api.load("invoices", INVOICES + "I4,C2,2026-11-01,2026-12-20,40.00\n")
    second = api.get("/changes")["latest"]["id"]
    refused = api.get("/changes", 400, start=second, end=first)
    assert refused["error"]["code"] == "wrong_order"
