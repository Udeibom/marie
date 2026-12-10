"""FastAPI application factory, health check, logging, and error handlers."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, get_settings
from app.db import Database

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"


def mask_phone(phone: str | None) -> str:
    """Mask a phone number for safe logging (e.g. '+23480****1234')."""
    if not phone:
        return ""
    cleaned = phone.strip()
    if cleaned.lower() == "anonymous":
        return "anonymous"
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    if len(cleaned) <= 8:
        return f"{cleaned[:2]}****{cleaned[-2:]}"
    prefix_len = min(6, len(cleaned) - 5)
    return f"{cleaned[:prefix_len]}****{cleaned[-4:]}"


class _JsonLogFormatter(logging.Formatter):
    """Emit structured JSON log records without leaking raw secrets."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: int = logging.INFO) -> None:
    """Configure root structured logging once for the application."""
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(_JsonLogFormatter())
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setFormatter(_JsonLogFormatter())


class AppError(Exception):
    """Application-level error rendered in the uniform error JSON envelope."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
            return _error_response(
                exc.status_code,
                str(exc.detail["code"]),
                str(exc.detail["message"]),
            )
        code = f"http_{exc.status_code}"
        message = str(exc.detail) if exc.detail else "Request failed"
        return _error_response(exc.status_code, code, message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else None
        message = first.get("msg", "Invalid request") if first else "Invalid request"
        return _error_response(422, "validation_error", message)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger = logging.getLogger("app.error")
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        return _error_response(500, "internal_error", "Internal server error")


def create_app(
    settings: Settings | None = None,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging()
    logger = logging.getLogger("app.main")

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        logger.info(
            "Cold start: Paris-World backend initializing (env=%s, port=%s, host=%s)",
            resolved_settings.APP_ENV,
            resolved_settings.PORT,
            resolved_settings.PUBLIC_HOST,
        )
        db_instance: Database | None = getattr(fastapi_app.state, "db", None)
        owns_db = False
        if (
            db_instance is None
            and resolved_settings.SUPABASE_URL.strip()
            and resolved_settings.SUPABASE_SERVICE_ROLE_KEY.strip()
        ):
            db_instance = await Database.connect(resolved_settings)
            owns_db = True

        maintenance_task: asyncio.Task[None] | None = None
        if db_instance is not None:
            try:
                await db_instance.verify_schema()
            except Exception:
                if owns_db:
                    await db_instance.close()
                raise
            fastapi_app.state.db = db_instance
            fastapi_app.state.db_ready = True
            if resolved_settings.APP_ENV != "test":
                from app.father.pulse import maintenance_loop

                maintenance_task = asyncio.create_task(
                    maintenance_loop(db_instance, resolved_settings)
                )
        else:
            fastapi_app.state.db = None
            fastapi_app.state.db_ready = False

        try:
            yield
        finally:
            if maintenance_task is not None:
                maintenance_task.cancel()
                with suppress(asyncio.CancelledError):
                    await maintenance_task
            if owns_db and fastapi_app.state.db is not None:
                await fastapi_app.state.db.close()
            logger.info("Shutting down Paris-World backend")

    fastapi_app = FastAPI(
        title="Paris-World Voice Exchange",
        version="0.1.0",
        lifespan=lifespan,
    )
    fastapi_app.state.settings = resolved_settings
    fastapi_app.state.db = None
    fastapi_app.state.db_ready = False

    if resolved_settings.is_development:
        fastapi_app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    _register_exception_handlers(fastapi_app)

    from app.holy_ghost.bridge import router as bridge_router
    from app.holy_ghost.sessions import router as session_router
    from app.son.gateways import outbound_router, router as twilio_router
    from app.son.stream import router as stream_router

    fastapi_app.include_router(session_router)
    fastapi_app.include_router(bridge_router)
    fastapi_app.include_router(outbound_router)
    fastapi_app.include_router(twilio_router)
    fastapi_app.include_router(stream_router)

    @fastapi_app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        db_ok = bool(getattr(request.app.state, "db_ready", False))
        return {"status": "ok", "db": db_ok}

    dist_dir = frontend_dist_dir if frontend_dist_dir is not None else FRONTEND_DIST_DIR
    if dist_dir.is_dir():
        dist_root = dist_dir.resolve()
        index_file = dist_root / "index.html"

        @fastapi_app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/") or full_path == "ws" or full_path.startswith("ws/"):
                raise HTTPException(
                    status_code=404,
                    detail={"code": "not_found", "message": "Not found"},
                )
            if full_path:
                candidate = (dist_root / full_path).resolve()
                if candidate.is_relative_to(dist_root) and candidate.is_file():
                    return FileResponse(candidate)
            if index_file.is_file():
                return FileResponse(index_file)
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": "Frontend index not found"},
            )

    return fastapi_app


app = create_app()
