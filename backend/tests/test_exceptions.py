from collections import defaultdict

from tests.conftest import Api
from tests.test_imports import CUSTOMERS, INVOICE_HEAD, PAYMENT_HEAD

AS_OF = "2026-12-31"


def detect(api: Api, as_of: str = AS_OF) -> dict:
    return api.post("/exceptions/run", {"as_of": as_of})


def by_rule(api: Api) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in api.get("/exceptions")["rows"]:
        if row["is_current"]:
            grouped[row["rule_id"]].append(row)
    return grouped


def test_findings_in_the_sample_files(sample_api: Api) -> None:
    detect(sample_api)
    found = by_rule(sample_api)

    (duplicate,) = found["AR-DUP-INV"]
    assert duplicate["classification"] == "potential"
    assert (duplicate["amount"], duplicate["severity"]) == ("420.00", "high")
    assert [r["label"] for r in duplicate["records"]] == ["INV-2008", "INV-2008"]

    (payments,) = found["AR-DUP-PMT"]
    assert payments["classification"] == "potential"
    assert payments["amount"] == "300.00"
    assert [r["label"] for r in payments["records"]] == ["PMT-3004", "PMT-3005"]

    overdue = {r["records"][0]["label"]: (r["amount"], r["severity"]) for r in found["AR-OVERDUE"]}
    assert overdue == {
        "INV-2002": ("500.00", "low"),
        "INV-2004": ("675.25", "medium"),
        "INV-2005": ("3000.00", "high"),
        "INV-2006": ("3000.00", "critical"),
        "INV-2008": ("420.00", "low"),
        "INV-2009": ("1310.00", "low"),
    }
    assert len(found["AR-OVERDUE"]) == 7  # INV-2008 is there twice.

    unapplied = {r["records"][0]["label"]: r["amount"] for r in found["AR-UNAPPLIED-PMT"]}
    # PMT-3006 and PMT-3007 name an invoice, so AR-ALLOC reports them instead.
    assert unapplied == {"PMT-3004": "300.00", "PMT-3005": "300.00"}
    assert [r["amount"] for r in found["AR-UNAPPLIED-CR"]] == ["75.00"]

    (missing,) = found["AR-MISSING-INFO"]
    assert (missing["records"][0]["label"], missing["amount"]) == ("INV-2007", "980.00")

    unmatched = {r["records"][0]["label"]: r["explanation"] for r in found["AR-ALLOC"]}
    assert unmatched.keys() == {"PMT-3006", "PMT-3007"}
    assert "more than one invoice with that number" in unmatched["PMT-3006"]
    assert "no invoice with that number" in unmatched["PMT-3007"]
    for rows in found.values():
        assert all(r["explanation"] and r["first_detected_on"] and r["records"] for r in rows)


def test_running_again_changes_nothing(sample_api: Api) -> None:
    detect(sample_api)
    before = sample_api.get("/exceptions")["rows"]
    again = detect(sample_api)
    assert (again["new_count"], again["cleared_count"]) == (0, 0)
    assert again["continuing_count"] == len([r for r in before if r["is_current"]])
    assert sample_api.get("/exceptions")["rows"] == before


def test_detection_never_changes_records(sample_api: Api) -> None:
    def books() -> tuple:
        return (
            sample_api.get("/receivables/summary", as_of=AS_OF),
            sample_api.get("/receivables/invoices", as_of=AS_OF, view="all"),
            sample_api.get("/receivables/settlements", as_of=AS_OF),
        )

    before = books()
    detect(sample_api)
    assert books() == before


def test_duplicate_numbers_ignore_punctuation_and_other_customers(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load(
        "invoices",
        INVOICE_HEAD
        + "INV-7,C1,2026-01-01,2027-01-31,10.00,USD\n"
        + "inv 7,C1,2026-02-01,2027-02-28,25.00,USD\n"
        + "INV-7,C2,2026-01-01,2027-01-31,10.00,USD\n"
        + "X1,C2,2026-03-01,2027-03-31,40.00,USD\n"
        + "X2,C2,2026-03-01,2027-03-31,40.00,USD\n",
    )
    detect(api)
    found = by_rule(api)["AR-DUP-INV"]
    assert {(r["severity"], r["amount"]) for r in found} == {("high", "10.00"), ("medium", "40.00")}


def test_duplicate_payment_window(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load(
        "payments",
        PAYMENT_HEAD
        + "P1,C1,2026-01-01,50.00,A,,,\nP2,C1,2026-01-04,50.00,B,,,\n"  # 3 days: flagged.
        + "P3,C1,2026-01-08,50.00,C,,,\n"  # 4 days after P2: not part of it.
        + "P4,C1,2026-05-01,50.00,chk-9,,,\nP5,C1,2026-08-01,50.00,CHK 9,,,\n"  # Same reference.
        + "P6,C2,2026-01-01,50.00,A,,,\nP7,C1,2026-01-01,51.00,A,,,\n",
    )
    detect(api)
    found = {
        tuple(r["label"] for r in e["records"]): e["severity"] for e in by_rule(api)["AR-DUP-PMT"]
    }
    assert found == {("P1", "P2"): "medium", ("P4", "P5"): "high"}


def test_over_allocation_is_confirmed_with_the_exact_amounts(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load(
        "invoices",
        INVOICE_HEAD
        + "I1,C1,2026-01-01,2027-01-31,100.00,USD\nI2,C1,2026-01-01,2027-01-31,300.00,USD\n",
    )
    api.load(
        "payments",
        PAYMENT_HEAD
        + "P1,C1,2026-02-01,120.00,r1,I1,110.00,\n"
        + "P1,C1,2026-02-01,120.00,r1,I2,50.00,\n",
    )
    detect(api)
    found = {e["title"]: e for e in by_rule(api)["AR-ALLOC"]}
    payment = found["Payment P1 is applied for more than its amount"]
    invoice = found["More is applied to invoice I1 than it was for"]
    assert (payment["amount"], payment["severity"]) == ("40.00", "critical")
    assert invoice["amount"] == "10.00"
    assert {payment["classification"], invoice["classification"]} == {"confirmed"}


def test_investigation_history(sample_api: Api) -> None:
    detect(sample_api)
    exception = by_rule(sample_api)["AR-DUP-INV"][0]
    url = f"/exceptions/{exception['id']}"
    sample_api.post(f"{url}/status", {"status": "investigating"})
    sample_api.post(f"{url}/notes", {"note": "Asked the customer for their copy."})

    refused = sample_api.post(f"{url}/status", {"status": "resolved"}, expect=400)
    assert refused["error"]["code"] == "outcome_required"
    no_reason = {"status": "resolved", "outcome": "not_a_discrepancy"}
    refused = sample_api.post(f"{url}/status", no_reason, expect=400)
    assert refused["error"]["code"] == "explanation_required"

    done = sample_api.post(f"{url}/status", {**no_reason, "note": "Two separate deliveries."})
    assert (done["status"], done["outcome"]) == ("resolved", "not_a_discrepancy")
    assert [(e["kind"], e["to_status"], e["actor"]) for e in done["events"]] == [
        ("detected", "open", None),
        ("status_changed", "investigating", "Ada"),
        ("note", None, "Ada"),
        ("status_changed", "resolved", "Ada"),
    ]
    # Detecting the same thing again must not reopen what a person decided.
    detect(sample_api)
    assert sample_api.get(url)["status"] == "resolved"
    reopened = sample_api.post(f"{url}/status", {"status": "open"})
    assert (reopened["status"], reopened["outcome"]) == ("open", None)


def test_importing_invoices_before_payments_leaves_no_false_alarms(sample_api: Api) -> None:
    """sample_api imports invoices first, so paid ones look overdue until payments arrive."""
    detect(sample_api)
    everything = sample_api.get("/exceptions")["rows"]
    cleared = sample_api.get("/exceptions", cleared_only=True)["rows"]
    assert cleared, "The sample files no longer cover this case."
    assert all(e["status"] == "open" and not e["is_current"] for e in cleared)

    active = sample_api.get("/exceptions", active_only=True)["rows"]
    assert {e["id"] for e in active} == {e["id"] for e in everything if e["is_current"]}
    board = sample_api.get("/dashboard", as_of=AS_OF)
    run = board["last_run"]
    assert board["open_exceptions"] == len(active) == run["new_count"] + run["continuing_count"]
    assert board["cleared_exceptions"] == len(cleared)
    assert all(e["is_current"] for e in board["top_exceptions"])

    # Somebody who is looking into one still has it on the list, to conclude it themselves.
    sample_api.post(f"/exceptions/{cleared[0]['id']}/status", {"status": "investigating"})
    active = sample_api.get("/exceptions", active_only=True)["rows"]
    assert cleared[0]["id"] in {e["id"] for e in active}
    after = sample_api.get("/dashboard", as_of=AS_OF)
    assert after["open_exceptions"] == board["open_exceptions"] + 1
    assert after["cleared_exceptions"] == board["cleared_exceptions"] - 1


def test_paid_invoice_is_marked_as_no_longer_detected_but_not_closed(sample_api: Api) -> None:
    detect(sample_api)
    exception = next(
        e for e in by_rule(sample_api)["AR-OVERDUE"] if e["records"][0]["label"] == "INV-2002"
    )
    sample_api.load("payments", PAYMENT_HEAD + "P9,C-1001,2026-12-30,200.00,z,INV-2002,200.00,\n")
    detect(sample_api)
    now = sample_api.get(f"/exceptions/{exception['id']}")
    assert (now["amount"], now["is_current"]) == ("300.00", True)
    assert "from USD 500.00 to USD 300.00" in now["events"][-1]["note"]

    sample_api.load("payments", PAYMENT_HEAD + "P10,C-1001,2026-12-31,300.00,y,INV-2002,300.00,\n")
    # The import checks the records itself.
    assert sample_api.get("/exceptions")["last_run"]["cleared_count"] == 1
    now = sample_api.get(f"/exceptions/{exception['id']}")
    assert (now["status"], now["is_current"], now["events"][-1]["kind"]) == (
        "open",
        False,
        "cleared",
    )


def only(api: Api, rule_id: str) -> dict:
    (found,) = [e for e in api.get("/exceptions")["rows"] if e["rule_id"] == rule_id]
    return found


OVERDUE = INVOICE_HEAD + "I1,C1,2026-11-01,2026-12-01,100.00,USD\n"


def test_a_check_for_another_date_leaves_todays_exceptions_alone(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load("invoices", OVERDUE)
    before = api.get("/exceptions")
    for day in ("2026-11-15", "2027-03-01"):  # Not due yet, and later than today.
        run = detect(api, day)
        assert not run["is_live"]
        assert api.get("/exceptions") == before
    assert len(api.get("/exceptions", active_only=True)["rows"]) == 1


def test_a_resolved_exception_that_comes_back_is_open_again(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load("invoices", OVERDUE)
    url = f"/exceptions/{only(api, 'AR-OVERDUE')['id']}"
    api.post(
        f"{url}/status",
        {"status": "resolved", "outcome": "discrepancy_corrected", "note": "They paid."},
    )
    detect(api)
    assert api.get(url)["status"] == "resolved"  # Still found, and the decision still stands.

    pay = (
        "payment_id,customer_id,payment_date,payment_amount,reference,invoice_number,applied_amount"
    )
    pay += ",reversal_date\n"
    row = "P1,C1,2026-12-05,100.00,r,I1,100.00,"
    api.load("payments", pay + row + "\n")
    gone = api.get(url)
    assert (gone["status"], gone["is_current"]) == ("resolved", False)

    api.correct("payments", pay + row + "2026-12-20\n")  # The check bounced.
    back = api.get(url)
    assert (back["status"], back["outcome"], back["is_current"]) == ("open", None, True)
    assert back["recurrences"] == 1
    assert [e["kind"] for e in back["events"]] == [
        "detected", "status_changed", "cleared", "reopened",
    ]  # fmt: skip
    # What was decided the first time is still there to read.
    assert back["events"][1]["outcome"] == "discrepancy_corrected"
    assert back["id"] in {e["id"] for e in api.get("/exceptions", active_only=True)["rows"]}


def test_a_third_copy_continues_the_same_exception(api: Api) -> None:
    row = "I1,C1,2026-12-20,2027-01-31,100.00,USD\n"
    api.load("customers", CUSTOMERS)
    api.load("invoices", INVOICE_HEAD + row * 2)
    first = only(api, "AR-DUP-INV")
    api.post(
        f"/exceptions/{first['id']}/status",
        {"status": "resolved", "outcome": "not_a_discrepancy", "note": "Two deliveries."},
    )
    api.load("invoices", INVOICE_HEAD + row * 3)
    now = only(api, "AR-DUP-INV")
    assert (now["id"], now["amount"], len(now["records"])) == (first["id"], "200.00", 3)
    # The decision was about two invoices, so it doesn't cover a third.
    assert now["status"] == "open"
    assert (
        "1 more record belongs to it" in api.get(f"/exceptions/{now['id']}")["events"][-1]["note"]
    )


def test_unmatched_lines_for_one_invoice_are_one_exception(api: Api) -> None:
    api.load("customers", CUSTOMERS)
    api.load(
        "payments",
        PAYMENT_HEAD
        + "P1,C1,2026-02-01,50.00,r,NOPE,20.00,2026-02-01\n"
        + "P1,C1,2026-02-01,50.00,r,nope,30.00,2026-02-02\n",
    )
    assert only(api, "AR-ALLOC")["amount"] == "50.00"
