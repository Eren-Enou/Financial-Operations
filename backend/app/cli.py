"""Development commands: `uv run python -m app.cli --help`."""

import argparse
import json
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config

from app.config import BACKEND_DIR, get_settings


def alembic_config(url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def migrate(url: str) -> None:
    command.upgrade(alembic_config(url), "head")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the database")
    commands.add_parser("setup", help="migrate, and add the demo data if the database is empty")
    serve = commands.add_parser("serve", help="run the API on this computer only")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")
    export = commands.add_parser("openapi", help="write the API description to a file")
    export.add_argument("path", type=Path)
    args = parser.parse_args()
    settings = get_settings()

    if args.command in ("migrate", "setup"):
        migrate(settings.database_url)
        print("Database is up to date.")
    if args.command == "setup":
        from app.demo.seed import seed_if_empty

        print(seed_if_empty(settings))
    if args.command == "serve":
        import uvicorn

        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        # The access log is off because it prints query strings, which can name customers.
        uvicorn.run(
            "app.main:create_app",
            factory=True,
            host="127.0.0.1",
            port=args.port,
            reload=args.reload,
            access_log=False,
        )
    if args.command == "openapi":
        from app.config import Settings
        from app.main import create_app

        app = create_app(Settings(environment="test", database_url="sqlite://"))
        args.path.write_text(
            json.dumps(app.openapi(), indent=1) + "\n", encoding="utf-8", newline="\n"
        )


if __name__ == "__main__":
    main()
