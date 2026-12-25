"""The sample files end to end, against totals worked out by hand (see samples/README.md)."""

from tests.conftest import Api

AS_OF = "2026-12-31"


def usd(api: Api, as_of: str = AS_OF) -> dict:
    currencies = api.get("/receivables/summary", as_of=as_of)["currencies"]
    return next(c for c in currencies if c["currency"] == "USD")


def test_totals_of_the_sample_files(sample_api: Api) -> None:
    total = usd(sample_api)
    assert total["invoiced"] == "16096.50"
    assert total["payments"] == "4471.25"
    assert total["credits"] == "575.00"
    assert total["outstanding"] == "12395.25"
    assert total["overdue"] == "8015.25"
    assert total["unapplied_payments"] == "1270.00"
    assert total["unapplied_credits"] == "75.00"
    assert total["net"] == "11050.25"
    assert total["difference"] == "0.00"
    assert {b["bucket"]: b["amount"] for b in total["buckets"]} == {
        "current": "3400.00",
        "days_1_30": "1340.00",
        "days_31_60": "675.25",
        "days_61_90": "3000.00",
        "days_over_90": "3000.00",
        "no_due_date": "980.00",
    }


def test_currencies_are_reported_apart(sample_api: Api) -> None:
    summary = sample_api.get("/receivables/summary", as_of=AS_OF)
    assert {c["currency"]: c["outstanding"] for c in summary["currencies"]} == {
        "CAD": "1310.00",
        "USD": "12395.25",
    }


def test_earlier_reporting_dates_ignore_what_came_later(sample_api: Api) -> None:
    # 27 October: INV-2001 is issued and unpaid, and no payment or credit exists yet.
    october = usd(sample_api, "2026-10-27")
    assert october["invoiced"] == october["outstanding"] == "10026.00"
    assert (october["payments"], october["credits"]) == ("0.00", "0.00")
    # A day later PMT-3001 pays INV-2001 in full.
    assert usd(sample_api, "2026-10-28")["outstanding"] == "8826.00"
    assert sample_api.get("/receivables/summary", as_of="2026-01-01")["currencies"] == []


def test_every_total_equals_the_sum_of_the_records_behind_it(sample_api: Api) -> None:
    total = usd(sample_api)
    base = {"as_of": AS_OF, "currency": "USD"}

    def open_sum(**params: str) -> str:
        sums = sample_api.get("/receivables/invoices", **base, **params)["sums"]
        return sums[0]["open_amount"] if sums else "0.00"

    assert open_sum(view="open") == total["outstanding"]
    assert open_sum(view="overdue") == total["overdue"]
    for bucket in total["buckets"]:
        assert open_sum(view="open", bucket=bucket["bucket"]) == bucket["amount"]
    for kind, name in (("payment", "unapplied_payments"), ("credit", "unapplied_credits")):
        sums = sample_api.get("/receivables/settlements", **base, kind=kind)["sums"]
        assert sums[0]["open_amount"] == total[name]


def test_customer_balances(sample_api: Api) -> None:
    rows = sample_api.get("/receivables/customers", as_of=AS_OF)["rows"]
    balances = {r["code"]: (r["totals"]["outstanding"], r["totals"]["net"]) for r in rows}
    assert balances == {
        "C-1001": ("500.00", "425.00"),
        "C-1002": ("3075.25", "2475.25"),
        "C-1003": ("6000.00", "6000.00"),
        "C-1004": ("1980.00", "1730.00"),
        "C-1005": ("840.00", "420.00"),
        "C-1006": ("1310.00", "1310.00"),
    }
    found = sample_api.get("/receivables/customers", as_of=AS_OF, q="delta")["rows"]
    assert [r["name"] for r in found] == ["Delta Ridge Builders, Inc."]
    overdue = sample_api.get("/receivables/customers", as_of=AS_OF, overdue_only=True)["rows"]
    assert {r["code"] for r in overdue} == {"C-1001", "C-1002", "C-1003", "C-1005", "C-1006"}


def test_customer_without_records_has_no_balance_rather_than_zero(api: Api) -> None:
    api.load("customers", "customer_id,customer_name\nC1,Acme\n")
    (row,) = api.get("/receivables/customers")["rows"]
    assert row["totals"] is None


def test_invoice_detail_explains_the_balance(sample_api: Api) -> None:
    row = sample_api.get("/receivables/invoices", as_of=AS_OF, q="INV-2005")["rows"][0]
    detail = sample_api.get(f"/invoices/{row['id']}", as_of=AS_OF)
    position = detail["position"]
    assert (position["amount"], position["paid"], position["credited"]) == (
        "5000.00",
        "1500.00",
        "500.00",
    )
    assert (position["outstanding"], position["days_past_due"]) == ("3000.00", 77)
    assert [(n["settlement_label"], n["amount"], n["counted"]) for n in detail["lines"]] == [
        ("PMT-3003", "1500.00", True),
        ("CR-4001", "500.00", True),
    ]
    # On an earlier date the later credit is listed, and marked as not counted.
    earlier = sample_api.get(f"/invoices/{row['id']}", as_of="2026-11-04")
    assert earlier["position"]["outstanding"] == "3500.00"
    assert [n["counted"] for n in earlier["lines"]] == [True, False]
    assert sample_api.get(f"/invoices/{row['id']}", as_of="2026-01-01")["position"] is None


def test_customer_detail_holds_all_history(sample_api: Api) -> None:
    row = sample_api.get("/receivables/customers", as_of=AS_OF, q="C-1001")["rows"][0]
    detail = sample_api.get(f"/customers/{row['customer_id']}", as_of=AS_OF)
    assert [i["number"] for i in detail["invoices"]] == ["INV-2002", "INV-2001"]
    assert [s["external_id"] for s in detail["settlements"]] == ["CR-4002", "PMT-3002", "PMT-3001"]


def test_sorting_and_paging(sample_api: Api) -> None:
    def numbers(**params: object) -> list[str]:
        rows = sample_api.get("/receivables/invoices", as_of=AS_OF, currency="USD", **params)
        return [r["number"] for r in rows["rows"]]

    by_due = numbers(sort="due_on")
    assert (by_due[0], by_due[-1]) == ("INV-2006", "INV-2007")  # Without a due date: last.
    assert numbers(sort="due_on", descending=True)[-1] == "INV-2007"
    assert numbers(sort="due_on", limit=3, offset=3) == by_due[3:6]
    first = sample_api.get("/receivables/invoices", as_of=AS_OF, currency="USD", limit=1)
    assert (first["total"], first["sums"][0]["open_amount"]) == (9, "12395.25")
