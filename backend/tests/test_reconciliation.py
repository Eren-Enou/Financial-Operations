"""An aging report against the calculated balances. Figures are worked out in samples/README.md."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.errors import ImmutableRecordError
from app.models import (
    BalanceReport,
    BalanceReportRow,
    Invoice,
    Reconciliation,
    ReconciliationLine,
)
from tests.conftest import SAMPLES, Api, Workspace

REPORT = (SAMPLES / "aging-summary.csv").read_bytes()
HEAD = "customer_id,customer_name,total\n"


def by_code(result: dict) -> dict[str, dict]:
    return {line["customer_code"]: line for line in result["lines"]}


def detail(api: Api, result: dict, code: str) -> dict:
    return api.get(
        f"/reconciliation/comparisons/{result['id']}/lines/{by_code(result)[code]['id']}"
    )


def hints(api: Api, result: dict, code: str) -> set[str]:
    return {hint["code"] for hint in detail(api, result, code)["hints"]}


def codes(rows: list[dict]) -> list[set[str]]:
    return [{issue["code"] for issue in row["issues"]} for row in rows]


def test_sample_report_line_by_line(sample_api: Api) -> None:
    result = sample_api.reconcile(REPORT, aged_by="due_date")
    lines = {
        code: (line["status"], line["report"], line["calculated"], line["difference"])
        for code, line in by_code(result).items()
    }
    assert lines == {
        "C-1001": ("matched", "500.00", "500.00", "0.00"),
        "C-1002": ("different", "2475.25", "3075.25", "-600.00"),
        "C-1003": ("not_in_report", None, "6000.00", None),
        "C-1004": ("matched", "1980.00", "1980.00", "0.00"),
        "C-1005": ("different", "420.00", "840.00", "-420.00"),
        "C-1007": ("unknown_customer", "260.00", None, None),
        "C-1030": ("unknown_customer", "6000.00", None, None),
    }
    assert (result["report_total"], result["calculated_total"], result["difference"]) == (
        "11635.25", "12395.25", "-760.00",
    )  # fmt: skip
    assert result["report"]["stated_total"] == "11635.25"
    assert (result["matched"], result["to_review"], result["is_complete"]) == (2, 5, True)
    # The same total as on the receivables page of that date.
    summary = sample_api.get("/receivables/summary", as_of="2026-12-31")["currencies"]
    usd = next(c for c in summary if c["currency"] == "USD")
    assert result["calculated_total"] == usd["outstanding"]


def test_groups_add_up_to_the_difference(sample_api: Api) -> None:
    result = sample_api.reconcile(REPORT)
    differences = {g["status"]: Decimal(g["difference"]) for g in result["groups"]}
    assert differences == {
        "matched": Decimal("0.00"),
        "different": Decimal("-1020.00"),
        "not_in_report": Decimal("-6000.00"),
        "unknown_customer": Decimal("6260.00"),
    }
    assert sum(differences.values()) == Decimal(result["difference"])
    for side in ("report", "calculated"):
        total = sum(Decimal(g[side]) for g in result["groups"] if g[side] is not None)
        assert total == Decimal(result[f"{side}_total"])


def test_differences_come_with_possible_explanations_and_no_verdict(sample_api: Api) -> None:
    result = sample_api.reconcile(REPORT, aged_by="due_date")
    # Two unapplied payments of 300.00 are the whole difference.
    assert "other_definition" in hints(sample_api, result, "C-1002")
    # INV-2008 is recorded twice here.
    assert "record_of_that_size" in hints(sample_api, result, "C-1005")
    # The total agrees, but INV-2007 has no due date here.
    assert hints(sample_api, result, "C-1004") == {"aging_differs"}
    assert hints(sample_api, result, "C-1001") == set()
    # The same name under another ID is pointed out, and never matched.
    assert "same_name" in hints(sample_api, result, "C-1003")
    assert "same_name" in hints(sample_api, result, "C-1030")
    assert "unknown_customer" in hints(sample_api, result, "C-1007")
    texts = [
        hint["text"].casefold()
        for code in by_code(result)
        for hint in detail(sample_api, result, code)["hints"]
    ]
    assert texts
    assert not any(word in text for text in texts for word in ("error", "wrong", "incorrect"))


def test_drill_down_to_records_and_source_rows(sample_api: Api) -> None:
    result = sample_api.reconcile(REPORT, aged_by="due_date")
    line = detail(sample_api, result, "C-1002")
    assert [r["raw"]["total"] for r in line["report_rows"]] == ["2,475.25"]  # As uploaded.
    assert {(r["label"], r["open_amount"]) for r in line["records"]} == {
        ("INV-2003", "2400.00"), ("INV-2004", "675.25"),
        ("PMT-3004", "-300.00"), ("PMT-3005", "-300.00"),
    }  # fmt: skip
    assert line["parts"]["outstanding"] == "3075.25"
    assert line["parts"]["net"] == "2475.25"
    assert {(b["bucket"], b["report"], b["calculated"]) for b in line["buckets"]} >= {
        ("current", "1800.00", "2400.00"),
        ("days_31_60", "675.25", "675.25"),
    }
    invoice = next(r for r in line["records"] if r["type"] == "invoice")
    source = sample_api.get(f"/invoices/{invoice['id']}")["source_record_id"]
    assert sample_api.get(f"/source-records/{source}")["raw"]["invoice_number"] == invoice["label"]


def test_net_basis_compares_with_net_balances(sample_api: Api) -> None:
    content = HEAD + "C-1001,,425.00\nC-1002,,2475.25\nC-1003,,6000\nC-1004,,1730\nC-1005,,(5.00)\n"
    result = sample_api.reconcile(content, basis="net_of_unapplied")
    lines = by_code(result)
    assert {code for code, line in lines.items() if line["status"] == "matched"} == {
        "C-1001", "C-1002", "C-1003", "C-1004",
    }  # fmt: skip
    # A negative balance is a real figure: the customer has more credit than open invoices.
    assert (lines["C-1005"]["report"], lines["C-1005"]["difference"]) == ("-5.00", "-425.00")
    summary = sample_api.get("/receivables/summary", as_of="2026-12-31")["currencies"]
    assert result["calculated_total"] == next(c["net"] for c in summary if c["currency"] == "USD")


def test_same_reporting_date_is_used_on_both_sides(sample_api: Api) -> None:
    # On 27 October nothing had been paid, and INV-2002 didn't exist yet.
    result = sample_api.reconcile(HEAD + "C-1001,,1200.00\n", as_of="2026-10-27")
    assert by_code(result)["C-1001"]["status"] == "matched"
    assert (
        sample_api.reconcile(HEAD + "C-1001,,1.00\n", as_of="2027-01-01", expect=400)["error"][
            "code"
        ]
        == "future_date"
    )


def test_timing_difference_is_suggested(sample_api: Api) -> None:
    # PMT-3002 of 18 December isn't in the report yet.
    result = sample_api.reconcile(HEAD + "C-1001,,850.50\n", as_of="2026-12-19")
    line = detail(sample_api, result, "C-1001")
    hint = next(h for h in line["hints"] if h["code"] == "timing")
    assert "2026-12-17" in hint["text"]


# --- Files that must not be compared ---------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "code", "mentions"),
    [
        (
            "customer_id,currency,total\nC-1001,USD,500\nC-1006,CAD,1310\n",
            "mixed_currency",
            "CAD on row 3",
        ),
        (
            "customer_id,report_date,total\nC-1001,2026-12-31,500\nC-1002,2026-11-30,1\n",
            "mixed_reporting_date",
            "2026-11-30 on row 3",
        ),
        ("Aging report\n\ncustomer_id,total\nC-1001,1\n", "no_columns", "column names"),
        ("customer,amount\nBirch,500\n", "column_not_mapped", "Customer ID"),
        ("customer_id,total\nC-1001,abc\n", "no_usable_rows", "isn't a valid amount"),
        ("", "empty_file", "empty"),
        ('customer_id,total\nC-1001,"500\n', "malformed_csv", "valid CSV"),
    ],
)
def test_unusable_files_are_refused_and_nothing_is_stored(
    sample_api: Api, sample_workspace: Workspace, content: str, code: str, mentions: str
) -> None:
    response = sample_api.client.post(
        "/api/reconciliation/reports",
        headers=sample_api.headers,
        files={"file": ("aging.csv", content.encode(), "text/csv")},
        data={"as_of": "2026-12-31", "currency": "USD", "basis": "open_invoices"},
    )
    assert response.status_code in (400, 422)
    error = response.json()["error"]
    assert error["code"] == code
    assert mentions in error["message"]
    with sample_workspace.new_session(1) as session:
        assert session.scalar(select(func.count(BalanceReport.id))) == 0
        assert session.scalar(select(func.count(BalanceReportRow.id))) == 0


def test_basis_date_and_currency_are_never_assumed(sample_api: Api) -> None:
    for missing in ("as_of", "currency", "basis"):
        data = {"as_of": "2026-12-31", "currency": "USD", "basis": "open_invoices"}
        del data[missing]
        sample_api.request(
            "POST",
            "/reconciliation/reports",
            422,
            files={"file": ("aging.csv", REPORT, "text/csv")},
            data=data,
        )


def test_columns_can_be_chosen(sample_api: Api) -> None:
    content = "Code,Owes\nC-1001,500.00\n"
    refused = sample_api.reconcile(content, expect=400)["error"]
    assert refused["details"]["headers"] == ["Code", "Owes"]
    result = sample_api.reconcile(content, mapping='{"customer_id": "Code", "total": "Owes"}')
    assert by_code(result)["C-1001"]["status"] == "matched"
    for mapping in ("nonsense", "[1]", '{"total": 5}'):
        sample_api.reconcile(content, mapping=mapping, expect=400)
    sample_api.reconcile(content, mapping='{"customer_id": "Code", "total": "No"}', expect=400)


# --- Incomplete and doubtful rows ------------------------------------------------------------


def test_duplicate_and_unreadable_rows_are_kept_and_not_guessed(sample_api: Api) -> None:
    result = sample_api.reconcile(
        HEAD
        + "C-1001,Birch,200.00\nC-1001,Birch,300.00\n"  # 500.00 together, but is that meant?
        + "C-1002,Copperfield,\n"  # No figure.
        + "C-1003,Delta,6000.00\n"
        + ",No ID,10.00\n"
        + "Total,,6510.00\n"
    )
    lines = by_code(result)
    assert (lines["C-1001"]["status"], lines["C-1001"]["report"]) == ("duplicate_in_report", None)
    assert (lines["C-1002"]["status"], lines["C-1002"]["report"]) == ("unreadable_in_report", None)
    assert lines["C-1001"]["calculated"] == "500.00"
    assert result["is_complete"] is False
    assert result["report"]["rows_without_customer"] == 1
    assert (result["report_total"], result["calculated_total"]) == ("6000.00", "12395.25")
    differences = sum(Decimal(g["difference"]) for g in result["groups"])
    assert differences == Decimal(result["difference"])
    assert {n["code"] for n in result["report"]["notices"]} == {"total_does_not_add_up"}

    rows = sample_api.get(f"/reconciliation/reports/{result['report']['id']}/rows")
    assert [row["status"] for row in rows] == [
        "duplicate", "duplicate", "rejected", "usable", "rejected", "report_total",
    ]  # fmt: skip
    assert codes(rows)[2] == {"missing_value"}
    assert len(detail(sample_api, result, "C-1001")["report_rows"]) == 2


def test_unreadable_and_readable_row_of_one_customer(sample_api: Api) -> None:
    result = sample_api.reconcile(HEAD + "C-1001,,500.00\nC-1001,,oops\nC-1003,,6000.00\n")
    assert by_code(result)["C-1001"]["status"] == "unreadable_in_report"


def test_missing_is_not_zero(sample_api: Api) -> None:
    result = sample_api.reconcile(HEAD + "C-1006,Granite,0.00\nC-1001,Birch,500.00\n")
    line = by_code(result)["C-1006"]  # Its only invoice is in CAD.
    assert (line["status"], line["report"], line["calculated"]) == ("no_records", "0.00", None)


def test_customer_with_a_zero_balance_may_be_left_out(api: Api) -> None:
    api.load("customers", "customer_id,customer_name\nC1,Acme\nC2,Bolt\n")
    head = "invoice_number,customer_id,invoice_date,due_date,amount\n"
    api.load("invoices", head + "I1,C1,2026-10-01,2026-10-31,10\nI2,C2,2026-10-01,2026-10-31,20\n")
    api.load(
        "payments",
        "payment_id,customer_id,payment_date,payment_amount,reference,invoice_number,applied_amount\n"
        "P1,C1,2026-11-01,10,r,I1,10\n",
    )
    result = api.reconcile(HEAD + "C2,Bolt,20.00\n")
    assert result["zero_not_listed"] == 1
    assert list(by_code(result)) == ["C2"]


def test_buckets_that_do_not_add_up_are_pointed_out(sample_api: Api) -> None:
    result = sample_api.reconcile(
        REPORT.replace(
            b"C-1001,Birch Lane Cafe,2026-12-31,USD,0.00",
            b"C-1001,Birch Lane Cafe,2026-12-31,USD,1.00",
        )
    )
    rows = sample_api.get(f"/reconciliation/reports/{result['report']['id']}/rows")
    assert codes(rows)[0] == {"buckets_do_not_add_up"}


def test_rows_that_were_not_imported_are_a_possible_explanation(sample_api: Api) -> None:
    sample_api.load(
        "invoices",
        "invoice_number,customer_id,invoice_date,due_date,amount\n"
        "INV-3001,C-1001,2026-12-20,2027-01-19,\nINV-3002,C-1003,2026-12-20,2027-01-19,1.00\n",
    )
    result = sample_api.reconcile(HEAD + "C-1001,,640.00\n")
    line = detail(sample_api, result, "C-1001")
    hint = next(h for h in line["hints"] if h["code"] == "rows_not_imported")
    assert hint["text"].startswith("1 row for this customer")


# --- Evidence --------------------------------------------------------------------------------


def test_reconciling_changes_no_accounting_record(
    sample_api: Api, sample_workspace: Workspace
) -> None:
    def books() -> tuple:
        return (
            sample_api.get("/receivables/summary", as_of="2026-12-31"),
            sample_api.get("/receivables/invoices", view="all"),
            sample_api.get("/exceptions"),
            sample_api.get("/imports"),
        )

    before = books()
    sample_api.reconcile(REPORT)
    assert books() == before
    with sample_workspace.new_session(1) as session:
        report = session.scalars(select(BalanceReport)).one()
        assert report.content == REPORT  # Byte for byte.
        for model, name in (
            (BalanceReport, "as_of"),
            (BalanceReportRow, "raw"),
            (Reconciliation, "groups"),
            (ReconciliationLine, "report_minor"),
        ):
            record = session.scalars(select(model)).first()
            setattr(record, name, None)
            with pytest.raises(ImmutableRecordError):
                session.flush()
            session.rollback()
        assert session.scalar(select(func.count(Invoice.id))) == 11


def test_the_same_report_is_stored_once(sample_api: Api) -> None:
    first = sample_api.reconcile(REPORT)
    again = sample_api.reconcile(REPORT, expect=409)["error"]
    assert (again["code"], again["details"]) == (
        "duplicate_report",
        {"report_id": first["report"]["id"]},
    )
    # Read with another meaning, the same file is another comparison.
    sample_api.reconcile(REPORT, basis="net_of_unapplied")
    assert len(sample_api.get("/reconciliation/reports")) == 2


def test_earlier_result_stays_explainable_after_a_correction(sample_api: Api) -> None:
    first = sample_api.reconcile(REPORT)
    before = detail(sample_api, first, "C-1002")
    sample_api.correct(
        "invoices",
        "invoice_number,customer_id,invoice_date,due_date,amount\n"
        "INV-2003,C-1002,2026-12-10,2027-01-09,1800.00\n",
    )
    stored = sample_api.get(f"/reconciliation/comparisons/{first['id']}")
    assert stored["records_changed_since"] is True
    assert stored["lines"] == first["lines"]  # The result still says what was compared.
    now = detail(sample_api, first, "C-1002")
    assert now["calculated"] == before["calculated"] == "3075.25"
    assert now["calculated_now"] == "2475.25"
    corrected = {r["label"]: r["corrected_since"] for r in now["records"]}
    assert corrected["INV-2003"] and not corrected["INV-2004"]
    assert next(r for r in now["records"] if r["label"] == "INV-2003")["open_amount"] == "2400.00"

    second = sample_api.post(
        f"/reconciliation/reports/{first['report']['id']}/comparisons", expect=201
    )
    assert by_code(second)["C-1002"]["status"] == "matched"
    assert [c["id"] for c in second["report"]["comparisons"]] == [second["id"], first["id"]]
    assert second["records_changed_since"] is False


def test_reports_stay_in_their_organization(sample_api: Api, sample_workspace: Workspace) -> None:
    other = Api(sample_workspace.client, sample_workspace.cleo, sample_workspace.org_b)
    result = sample_api.reconcile(REPORT)
    report, line = result["report"]["id"], result["lines"][0]["id"]
    assert other.get("/reconciliation/reports") == []
    other.get(f"/reconciliation/comparisons/{result['id']}", 404)
    other.get(f"/reconciliation/comparisons/{result['id']}/lines/{line}", 404)
    other.get(f"/reconciliation/reports/{report}/rows", 404)
    other.post(f"/reconciliation/reports/{report}/comparisons", expect=404)
    # The same file is new there, and is compared with that organization's records only.
    theirs = other.reconcile(REPORT)
    assert theirs["calculated_total"] == "0.00"
    assert {item["status"] for item in theirs["lines"]} == {"unknown_customer"}
    assert not any(e["action"].startswith("report.") for e in sample_api.get("/audit")[2:])


def test_other_currency_is_compared_apart(sample_api: Api) -> None:
    result = sample_api.reconcile(HEAD + "C-1006,Granite,1310.00\n", currency="cad")
    assert result["report"]["currency"] == "CAD"
    assert (result["calculated_total"], result["difference"]) == ("1310.00", "0.00")
