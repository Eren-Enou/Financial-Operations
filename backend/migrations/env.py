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
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            render_as_batch=connection.dialect.name == "sqlite",
            render_item=render_item,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run()
