from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from app.demo.seed import seed_if_empty
from app.main import create_app
from tests.conftest import Api, TestClient, _settings, migrate


@pytest.mark.parametrize("today", [date(2026, 12, 24), date(2027, 3, 1), date(2028, 2, 29)])
def test_demo_data_exercises_every_rule_on_any_day(tmp_path: Path, today: date) -> None:
    settings = _settings(tmp_path / "demo.db", today)
    migrate(settings.database_url)
    assert "Added" in seed_if_empty(settings, today)
    assert "already" in seed_if_empty(settings, today)

    app = create_app(settings)
    with TestClient(app) as client:
        api = Api(client, user=1, org=1)
        rules = Counter(e["rule_id"] for e in api.get("/exceptions")["rows"])
        assert rules.keys() == {r["id"] for r in api.get("/exceptions/rules")}
        summary = api.get("/receivables/summary", as_of=today.isoformat())["currencies"]
        assert all(c["difference"] == "0.00" for c in summary)
        usd = next(c for c in summary if c["currency"] == "USD")
        assert all(bucket["invoices"] > 0 for bucket in usd["buckets"])
        comparison = api.get("/reconciliation/reports")[0]["comparisons"][0]
        groups = api.get(f"/reconciliation/comparisons/{comparison['id']}")["groups"]
        assert {g["status"] for g in groups} == {
            "matched", "different", "not_in_report", "unknown_customer",
        }  # fmt: skip
        assert comparison["is_complete"]
        waiting = next(b for b in api.get("/imports") if b["status"] == "previewed")
        assert len(api.proposals(waiting)) == 3
        found = api.get("/changes")["comparison"]
        assert found["separable"]
        kinds = Counter(item["kind"] for item in found["items"])
        assert kinds["new"] and kinds["continuing"] and kinds["no_longer_detected"]
        assert {"records", "date"} <= {item["cause"] for item in found["items"]}

        small = Api(client, user=1, org=2).get("/receivables/summary", as_of=today.isoformat())
        assert small["currencies"][0]["outstanding"] == "1858.75"
    app.state.engine.dispose()
