"""Alembic entry point. Uses the application's own settings and metadata."""

from alembic import context

from app.config import get_settings
from app.db import UtcDateTime, make_engine
from app.models import Base

config = context.config


def render_item(type_: str, obj: object, autogen_context: object) -> str | bool:
    # Migrations are history: they must not depend on application classes that may change.
    if type_ == "type" and isinstance(obj, UtcDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run() -> None:
    url = config.get_main_option("sqlalchemy.url") or get_settings().database_url
    engine = make_engine(url)
    is_sqlite = engine.dialect.name == "sqlite"
    with engine.connect() as connection:
        if is_sqlite:
            # Changing a table in SQLite means copying it and dropping the old one, which the
            # foreign keys to it would forbid. They are checked at the end instead. The explicit
            # BEGIN makes it all one transaction: a failed upgrade leaves the database as it was.
            connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
            connection.commit()
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=is_sqlite,
            transactional_ddl=True,
            render_item=render_item,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
            if is_sqlite and (
                broken := connection.exec_driver_sql("PRAGMA foreign_key_check").all()
            ):
                raise RuntimeError(f"The upgrade would leave {len(broken)} broken references.")
        connection.commit()
    engine.dispose()


run()
