from tests.conftest import Api
from tests.test_exceptions import by_rule, detect


def test_task_from_an_exception_carries_its_records(sample_api: Api) -> None:
    detect(sample_api)
    exception = by_rule(sample_api)["AR-MISSING-INFO"][0]
    task = sample_api.post(
        "/tasks",
        {"title": "Find the due date", "exception_id": exception["id"], "assignee_id": 2},
        expect=201,
    )
    assert task["customer"]["label"] == "Evergreen Property Group"
    assert task["invoice"]["label"] == "INV-2007"
    assert (task["assignee"], task["created_by"]) == ("Ben", "Ada")
    detail = sample_api.get(f"/exceptions/{exception['id']}")
    assert [t["id"] for t in detail["tasks"]] == [task["id"]]
    assert detail["events"][-1]["kind"] == "task_created"


def test_task_life_cycle(sample_api: Api) -> None:
    task = sample_api.post("/tasks", {"title": "  Call Birch Lane  ", "due_on": "2026-12-30"}, 201)
    url = f"/tasks/{task['id']}"
    assert (task["title"], task["status"], task["priority"]) == (
        "Call Birch Lane",
        "open",
        "normal",
    )

    changed = sample_api.request(
        "PATCH", url, json={"status": "waiting", "priority": "high", "assignee_id": 2}
    )
    assert (changed["status"], changed["priority"], changed["due_on"]) == (
        "waiting",
        "high",
        "2026-12-30",
    )
    cleared = sample_api.request("PATCH", url, json={"due_on": None, "assignee_id": None})
    assert (cleared["due_on"], cleared["assignee"]) == (None, None)

    noted = sample_api.post(f"{url}/notes", {"body": "Left a message."}, 201)
    assert [(n["author"], n["body"]) for n in noted["notes"]] == [("Ada", "Left a message.")]

    sample_api.request("PATCH", url, 400, json={"status": "resolved"})
    sample_api.post(f"{url}/resolve", {"resolution": "   "}, 422)
    done = sample_api.post(f"{url}/resolve", {"resolution": "They paid by card."})
    assert (done["status"], done["resolution"], done["resolved_by"]) == (
        "resolved",
        "They paid by card.",
        "Ada",
    )
    sample_api.request("PATCH", url, 400, json={"title": "Changed afterwards"})
    assert sample_api.post(f"{url}/reopen")["resolution"] is None

    actions = [e["action"] for e in sample_api.get("/audit", entity_type="task")]
    assert actions == [
        f"task.{a}" for a in ("reopened", "resolved", "updated", "updated", "created")
    ]


def customer_id(api: Api, code: str) -> int:
    return api.get("/receivables/customers", q=code)["rows"][0]["customer_id"]


def test_promise_to_pay_is_exact_and_changes_no_balance(sample_api: Api) -> None:
    customer = customer_id(sample_api, "C-1003")
    before = sample_api.get("/receivables/summary")
    body = {
        "customer_id": customer,
        "amount": "1,500.10",
        "currency": "USD",
        "promised_on": "2026-12-20",
        "expected_on": "2027-01-05",
    }
    promise = sample_api.post("/promises", body, 201)
    assert (promise["amount"], promise["status"]) == ("1500.10", "open")
    assert sample_api.get("/receivables/summary") == before
    assert (
        sample_api.post(f"/promises/{promise['id']}/status", {"status": "kept"})["status"] == "kept"
    )

    for change in ({"amount": "0"}, {"amount": "1.005"}, {"expected_on": "2026-12-01"}):
        sample_api.post("/promises", {**body, **change}, 400)


def test_correspondence_is_recorded_and_never_sent(sample_api: Api) -> None:
    body = {
        "customer_id": customer_id(sample_api, "C-1002"),
        "channel": "email",
        "status": "draft",
        "subject": "Invoice INV-2004",
        "body": "A reminder about invoice INV-2004.",
    }
    draft = sample_api.post("/correspondence", body, 201)
    assert (draft["status"], draft["occurred_on"]) == ("draft", None)
    sample_api.post("/correspondence", {**body, "status": "logged"}, 400)
    logged = sample_api.post(f"/correspondence/{draft['id']}/log", {"occurred_on": "2026-12-22"})
    assert (logged["status"], logged["occurred_on"]) == ("logged", "2026-12-22")
    sample_api.post(f"/correspondence/{draft['id']}/log", {"occurred_on": "2026-12-23"}, 400)


def test_records_must_belong_together(sample_api: Api) -> None:
    invoice = sample_api.get("/receivables/invoices", view="all", q="INV-2003")["rows"][0]
    other = customer_id(sample_api, "C-1001")
    body = {"title": "Mismatch", "customer_id": other, "invoice_id": invoice["id"]}
    assert sample_api.post("/tasks", body, 400)["error"]["code"] == "wrong_customer"
    body.pop("customer_id")
    assert sample_api.post("/tasks", body, 201)["customer"]["label"] == "Copperfield Dental"


def test_dashboard_reports_calculated_figures(sample_api: Api) -> None:
    detect(sample_api)
    sample_api.post("/tasks", {"title": "Late", "due_on": "2026-12-01"}, 201)
    sample_api.post("/tasks", {"title": "Later", "due_on": "2027-02-01", "assignee_id": 1}, 201)
    board = sample_api.get("/dashboard", as_of="2026-12-31")
    summary = sample_api.get("/receivables/summary", as_of="2026-12-31")
    assert board["currencies"] == summary["currencies"]
    active = sample_api.get("/exceptions", active_only=True)["rows"]
    assert board["open_exceptions"] == len(active)
    assert sum(s["count"] for s in board["exceptions_by_severity"]) == len(active)
    assert sum(r["count"] for r in board["exceptions_by_rule"]) == len(active)
    assert board["top_exceptions"][0]["severity"] == "critical"
    assert (board["open_tasks"], board["overdue_tasks"], board["unassigned_tasks"]) == (2, 1, 1)
    assert [t["title"] for t in board["next_tasks"]] == ["Late", "Later"]
    assert [i["record_type"] for i in board["recent_imports"]] == [
        "credits", "payments", "invoices", "customers",
    ]  # fmt: skip
    assert board["recent_accounting"][0]["label"] == "PMT-3007"


def test_dashboard_of_an_empty_organization(api: Api) -> None:
    board = api.get("/dashboard")
    assert (board["currencies"], board["last_run"], board["open_exceptions"]) == ([], None, 0)
