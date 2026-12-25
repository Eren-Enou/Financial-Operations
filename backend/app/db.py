"""Database access, with two guarantees that no caller has to remember.

1. Organization isolation. A session works for one organization. Every ORM query on an
   `OrgScoped` model is filtered to it, and every write is checked against it. A session with
   no organization gets an error, not everyone's data. Two independent checks back this up:
   a loaded record of another organization raises an error, and composite foreign keys stop a
   row from pointing at another organization's row.
2. Preservation. Models list the fields that must stay as they were first recorded in
   `__immutable__`. Changing one, or deleting such a record, raises `ImmutableRecordError`.
   The one exception is an accepted correction: it may change the `__correctable__` fields,
   and only in the same flush that stores the correction with the values it replaces.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from sqlalchemy import (
    BigInteger,
    DateTime,
    Engine,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    create_engine,
    event,
    inspect,
)
from sqlalchemy.engine import make_url
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    ORMExecuteState,
    Session,
    mapped_column,
    sessionmaker,
    with_loader_criteria,
)
from sqlalchemy.types import TypeDecorator

from app.errors import ImmutableRecordError, TenantIsolationError

ORG_KEY = "org_id"
_NO_ORG = -1  # Matches no row.

# SQLite only autoincrements a column declared INTEGER; PostgreSQL gets BIGINT.
BigId = BigInteger().with_variant(Integer, "sqlite")


class UtcDateTime(TypeDecorator[datetime]):
    """An aware UTC timestamp. SQLite drops the zone, so it's put back on the way out."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Timestamps must have a time zone.")
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def utc_now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )

    # Field names that never change once stored. "*" means the whole record.
    __immutable__: ClassVar[frozenset[str]] = frozenset()
    # Of those, the ones that a new object whose `authorizes(record)` is true may change.
    __correctable__: ClassVar[frozenset[str]] = frozenset()
    # Fields that can be filled in once and never again.
    __write_once__: ClassVar[frozenset[str]] = frozenset()

    def authorizes(self, record: "Base") -> bool:
        """Whether storing this object permits a change to the record. See RecordCorrection."""
        return False


class OrgScoped:
    """Mixin for every table that holds one organization's data."""

    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)


def org_fk(column: str, table: str, target: str = "id") -> ForeignKeyConstraint:
    """A foreign key that includes the organization, so it can't cross into another one."""
    return ForeignKeyConstraint(["org_id", column], [f"{table}.org_id", f"{table}.{target}"])


def make_engine(url: str) -> Engine:
    parsed = make_url(url)
    is_sqlite = parsed.get_backend_name() == "sqlite"
    if is_sqlite and parsed.database and parsed.database != ":memory:":
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args={"check_same_thread": False} if is_sqlite else {})
    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _configure(connection: Any, _record: Any) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")  # Off by default in SQLite.
            cursor.execute("PRAGMA journal_mode = WAL")
            cursor.execute("PRAGMA busy_timeout = 5000")
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False, autoflush=False)


def scope_to(session: Session, org_id: int) -> None:
    """Bind the session to one organization, for good."""
    current = session.info.get(ORG_KEY)
    if current is not None and current != org_id:
        raise TenantIsolationError("A session can't switch organization. Open a new one.")
    session.info[ORG_KEY] = org_id


def _is_immutable(cls: type) -> bool:
    return bool(getattr(cls, "__immutable__", None))


@event.listens_for(Session, "do_orm_execute")
def _filter_by_organization(state: ORMExecuteState) -> None:
    org_id = state.session.info.get(ORG_KEY)
    if org_id is None and any(issubclass(m.class_, OrgScoped) for m in state.all_mappers):
        raise TenantIsolationError("Organization data was queried without an organization.")
    if state.is_update or state.is_delete:
        for mapper in state.all_mappers:
            if _is_immutable(mapper.class_):
                raise ImmutableRecordError(f"{mapper.class_.__name__} can't be bulk changed.")
    if state.is_select or state.is_update or state.is_delete:
        scoped_to: int = _NO_ORG if org_id is None else org_id
        state.statement = state.statement.options(
            # Without include_aliases, SQLAlchemy silently skips a mixin's criteria altogether.
            with_loader_criteria(
                OrgScoped, lambda cls: cls.org_id == scoped_to, include_aliases=True
            )
        )


@event.listens_for(Base, "load", propagate=True)
def _check_loaded(target: Any, context: Any) -> None:
    """Should never fire. It turns a mistake in the filter above into an error, not a leak."""
    if not isinstance(target, OrgScoped) or context.session is None:
        return
    if target.org_id != context.session.info.get(ORG_KEY):
        raise TenantIsolationError(f"A {type(target).__name__} of another organization was loaded.")


@event.listens_for(Session, "before_flush")
def _check_writes(session: Session, _context: Any, _instances: Any) -> None:
    org_id = session.info.get(ORG_KEY)
    for obj in (*session.new, *session.dirty, *session.deleted):
        if not isinstance(obj, OrgScoped):
            continue
        if org_id is None:
            raise TenantIsolationError("Organization data was written without an organization.")
        if obj.org_id is None:
            obj.org_id = org_id
        elif obj.org_id != org_id:
            raise TenantIsolationError(
                f"{type(obj).__name__} belongs to another organization than this session."
            )

    for obj in session.deleted:
        if _is_immutable(type(obj)):
            raise ImmutableRecordError(f"{type(obj).__name__} can't be deleted.")
    for obj in session.dirty:
        model = type(obj)
        if not model.__immutable__ and not model.__write_once__:
            continue
        correctable = (
            model.__correctable__
            if model.__correctable__ and any(new.authorizes(obj) for new in session.new)
            else frozenset()
        )
        for attribute in inspect(obj).attrs:
            history = attribute.history
            if not history.has_changes() or attribute.key in correctable:
                continue
            if attribute.key in model.__write_once__ and tuple(history.deleted) in ((), (None,)):
                continue
            if model.__immutable__ & {"*", attribute.key} or attribute.key in model.__write_once__:
                raise ImmutableRecordError(
                    f"{model.__name__}.{attribute.key} is preserved as recorded."
                )


def session_scope(factory: sessionmaker[Session], org_id: int | None = None) -> Iterator[Session]:
    with factory() as session:
        if org_id is not None:
            scope_to(session, org_id)
        yield session
