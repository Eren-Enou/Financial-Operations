"""The application factory.

DEVELOPMENT ONLY. There is no authentication: anyone who can reach the port can act as anyone.
So the application refuses to start outside development and test, answers only requests from
this computer, and accepts only local host names, which stops a web page from reaching it
through DNS rebinding.
"""

import logging
import time
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import models  # noqa: F401  Registers every table.
from app.config import REPO_DIR, RUNNABLE_ENVIRONMENTS, Settings, get_settings
from app.db import make_engine, make_session_factory
from app.errors import DomainError
from app.modules.audit.api import router as audit_router
from app.modules.dashboard.api import router as dashboard_router
from app.modules.exceptions.api import router as exceptions_router
from app.modules.exceptions.changes_api import router as changes_router
from app.modules.identity.api import router as identity_router
from app.modules.imports.api import router as imports_router
from app.modules.receivables.api import router as receivables_router
from app.modules.reconciliation.api import router as reconciliation_router
from app.modules.records.api import router as records_router
from app.modules.workflow.api import router as workflow_router

log = logging.getLogger("finops")

LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
LOCAL_CLIENTS = {"127.0.0.1", "::1"}
FRONTEND_DIST = REPO_DIR / "frontend" / "dist"


def _error(status: int, code: str, message: str, details: object = None) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details or {}}}, status_code=status
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if settings.environment not in RUNNABLE_ENVIRONMENTS:
        raise RuntimeError(
            f"Refusing to start with FINOPS_ENVIRONMENT={settings.environment!r}. This version "
            "has only a development identity switch and no authentication."
        )
    is_test = settings.environment == "test"
    app = FastAPI(
        title="Financial Operations Workspace API",
        version="0.1.0",
        description=(
            "Development build. Identify the caller with the X-Dev-User-Id and "
            "X-Organization-Id headers. This is not authentication."
        ),
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(app.state.engine)

    @app.middleware("http")
    async def local_only_and_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        client = request.client.host if request.client else ""
        if client not in LOCAL_CLIENTS and not (is_test and client == "testclient"):
            return _error(403, "local_only", "This development build only answers local requests.")
        started = time.perf_counter()
        response = await call_next(request)
        # The path only: query strings can hold customer names.
        log.info(
            "%s %s %s %.0fms",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        return response

    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=[*LOCAL_HOSTS, *(["testserver"] if is_test else [])]
    )

    @app.exception_handler(DomainError)
    async def domain_error(_request: Request, error: DomainError) -> JSONResponse:
        return _error(error.status_code, error.code, error.message, error.details)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
        problems = [
            {"field": ".".join(str(part) for part in item["loc"][1:]), "message": item["msg"]}
            for item in error.errors()
        ]
        text = "; ".join(f"{p['field']}: {p['message']}" for p in problems)
        return _error(422, "invalid_request", f"Check the request. {text}", {"problems": problems})

    api = APIRouter(prefix="/api")

    @api.get("/health", tags=["System"])
    def health() -> dict[str, str]:
        return {"status": "ok", "environment": settings.environment}

    for router in (
        identity_router,
        dashboard_router,
        imports_router,
        receivables_router,
        reconciliation_router,
        records_router,
        exceptions_router,
        changes_router,
        workflow_router,
        audit_router,
    ):
        api.include_router(router)

    @api.api_route("/{path:path}", methods=["GET", "POST"], include_in_schema=False)
    def unknown_api_path(path: str) -> JSONResponse:
        return _error(404, "not_found", "That address doesn't exist.")

    app.include_router(api)

    if FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str) -> FileResponse:
            """Any other address belongs to the single-page application."""
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
