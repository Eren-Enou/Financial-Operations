import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.cli import migrate
from app.config import REPO_DIR, Settings
from app.db import make_engine, make_session_factory, scope_to
from app.main import create_app
from app.models import Membership, Organization, User

SAMPLES = REPO_DIR / "samples"


# "Today" in every test, so that a check as of this date is a live one.
TODAY = date(2026, 12, 31)


def _settings(path: Path, today: date = TODAY) -> Settings:
    return Settings(environment="test", database_url=f"sqlite:///{path.as_posix()}", today=today)


@pytest.fixture(scope="session")
def migrated_database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two organizations in a database built by the real migrations. Each test gets a copy."""
    path = tmp_path_factory.mktemp("db") / "empty.db"
    migrate(_settings(path).database_url)
    engine = make_engine(_settings(path).database_url)
    with make_session_factory(engine)() as session:
        session.add_all(
            [
                Organization(id=1, name="Org A", base_currency="USD"),
                Organization(id=2, name="Org B", base_currency="USD"),
                User(id=1, name="Ada", email="ada@example.com"),
                User(id=2, name="Ben", email="ben@example.com"),
                User(id=3, name="Cleo", email="cleo@example.com"),
            ]
        )
        session.flush()
        session.add_all(
            Membership(org_id=org, user_id=user, role="Bookkeeper")
            for org, user in ((1, 1), (1, 2), (2, 1), (2, 3))
        )
        session.commit()
    engine.dispose()
    return path


def _acceptance(proposals: list[Any] | None, reason: str = "Fixed in the source.") -> Any:
    if not proposals:
        return None
    return {
        "corrections": [{"key": p["key"], "digest": p["digest"]} for p in proposals],
        "reason": reason,
    }


@dataclass
class Workspace:
    """Two organizations. Ada works in both, Ben only in the first, Cleo only in the second."""

    client: TestClient
    new_session: Callable[[int | None], Session]
    org_a: int = 1
    org_b: int = 2
    ada: int = 1
    ben: int = 2
    cleo: int = 3

    def set_today(self, day: str) -> None:
        self.client.app.state.settings.today = date.fromisoformat(day)  # type: ignore[attr-defined]


def _open_copy(template: Path, path: Path) -> Iterator[Workspace]:
    shutil.copy(template, path)
    app = create_app(_settings(path))

    def new_session(org_id: int | None = None) -> Session:
        session = app.state.session_factory()
        if org_id is not None:
            scope_to(session, org_id)
        return session

    with TestClient(app) as client:
        yield Workspace(client, new_session)
    app.state.engine.dispose()


@pytest.fixture
def workspace(migrated_database: Path, tmp_path: Path) -> Iterator[Workspace]:
    yield from _open_copy(migrated_database, tmp_path / "test.db")


class Api:
    """The API as one user in one organization."""

    def __init__(self, client: TestClient, user: int, org: int) -> None:
        self.client = client
        self.headers = {"X-Dev-User-Id": str(user), "X-Organization-Id": str(org)}

    def request(self, method: str, path: str, expect: int = 200, **kwargs: Any) -> Any:
        response = self.client.request(method, f"/api{path}", headers=self.headers, **kwargs)
        assert response.status_code == expect, response.text
        return response.json()

    def get(self, path: str, expect: int = 200, **params: Any) -> Any:
        return self.request("GET", path, expect, params=params)

    def post(self, path: str, body: Any = None, expect: int = 200) -> Any:
        return self.request("POST", path, expect, json=body)

    def upload(
        self,
        record_type: str,
        content: str | bytes,
        *,
        date_format: str = "YYYY-MM-DD",
        filename: str = "test.csv",
        expect: int = 201,
    ) -> Any:
        data = content.encode() if isinstance(content, str) else content
        return self.request(
            "POST",
            "/imports",
            expect,
            files={"file": (filename, data, "text/csv")},
            data={"record_type": record_type, "date_format": date_format},
        )

    def commit(self, batch: Any, expect: int = 200, accept: Any = None) -> Any:
        """`accept` is a list of proposals to accept with the import."""
        return self.post(f"/imports/{batch['id']}/commit", _acceptance(accept), expect)

    def proposals(self, batch: Any) -> list[Any]:
        return self.get(f"/imports/{batch['id']}/corrections")

    def correct(self, record_type: str, content: str | bytes) -> Any:
        """Upload a file and accept every correction that it proposes."""
        batch = self.upload(record_type, content)
        proposals = self.proposals(batch)
        assert proposals, "The file proposes no correction."
        return self.commit(batch, accept=proposals)

    def load(self, record_type: str, content: str | bytes) -> Any:
        return self.commit(self.upload(record_type, content))

    def reconcile(
        self,
        content: str | bytes,
        *,
        as_of: str = "2026-12-31",
        currency: str = "USD",
        basis: str = "open_invoices",
        expect: int = 201,
        **more: str,
    ) -> Any:
        data = content.encode() if isinstance(content, str) else content
        return self.request(
            "POST",
            "/reconciliation/reports",
            expect,
            files={"file": ("aging.csv", data, "text/csv")},
            data={"as_of": as_of, "currency": currency, "basis": basis, **more},
        )

    def rows(self, batch: Any, **params: Any) -> list[Any]:
        return self.get(f"/imports/{batch['id']}/rows", **params)["rows"]

    def load_samples(self) -> None:
        for record_type in ("customers", "invoices", "payments", "credits"):
            self.load(record_type, (SAMPLES / f"{record_type}.csv").read_bytes())


@pytest.fixture
def api(workspace: Workspace) -> Api:
    return Api(workspace.client, workspace.ada, workspace.org_a)


@pytest.fixture
def api_b(workspace: Workspace) -> Api:
    return Api(workspace.client, workspace.cleo, workspace.org_b)


@pytest.fixture(scope="session")
def sample_database(migrated_database: Path) -> Path:
    """The same database with the sample files imported by the first organization."""
    path = migrated_database.with_name("samples.db")
    shutil.copy(migrated_database, path)
    app = create_app(_settings(path))
    with TestClient(app) as client:
        Api(client, 1, 1).load_samples()
    app.state.engine.dispose()
    return path


@pytest.fixture
def sample_workspace(sample_database: Path, tmp_path: Path) -> Iterator[Workspace]:
    yield from _open_copy(sample_database, tmp_path / "samples.db")


@pytest.fixture
def sample_api(sample_workspace: Workspace) -> Api:
    return Api(sample_workspace.client, sample_workspace.ada, sample_workspace.org_a)
