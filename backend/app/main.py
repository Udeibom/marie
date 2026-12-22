"""FastAPI application factory, health check, logging, and error handlers."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, get_settings
from app.db import Database
from app.observability import init_sentry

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
    init_sentry(
        dsn=resolved_settings.SENTRY_DSN,
        environment=resolved_settings.SENTRY_ENVIRONMENT,
        release=resolved_settings.SENTRY_RELEASE,
        traces_sample_rate=resolved_settings.SENTRY_TRACES_SAMPLE_RATE,
        app_env=resolved_settings.APP_ENV,
    )
    logger = logging.getLogger("app.main")
    boot_id = uuid4().hex[:12]
    started_at = datetime.now(timezone.utc)
    started_mono = time.monotonic()
    health_hits_mono: deque[float] = deque(maxlen=256)
    health_gaps_s: deque[float] = deque(maxlen=64)
    boot_state: dict[str, Any] = {
        "boot_id": boot_id,
        "started_at": started_at,
        "started_mono": started_mono,
        "last_health_at": None,
        "last_health_mono": None,
        "hits_mono": health_hits_mono,
        "gaps_s": health_gaps_s,
    }

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        logger.info(
            "COLD_START: Paris-World backend initializing (boot_id=%s, started_at=%s, env=%s, port=%s, host=%s)",
            boot_id,
            started_at.isoformat(),
            resolved_settings.APP_ENV,
            resolved_settings.PORT,
            resolved_settings.PUBLIC_HOST,
        )
        if (
            resolved_settings.APP_ENV != "test"
            and resolved_settings.GEMINI_API_KEY.strip()
        ):
            from app.son.chat import warm_gemini_client

            with suppress(Exception):
                warm_gemini_client(resolved_settings.GEMINI_API_KEY)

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
    fastapi_app.state.boot_state = boot_state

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
        state = request.app.state.boot_state
        now_dt = datetime.now(timezone.utc)
        now_mono = time.monotonic()

        prev_mono = state["last_health_mono"]
        ref_mono = prev_mono if prev_mono is not None else state["started_mono"]
        gap_s = round(max(0.0, now_mono - ref_mono), 3)
        state["gaps_s"].append(gap_s)
        state["hits_mono"].append(now_mono)
        state["last_health_mono"] = now_mono
        state["last_health_at"] = now_dt

        return {
            "status": "ok",
            "db": db_ok,
            "boot_id": state["boot_id"],
            "started_at": state["started_at"].isoformat(),
            "last_health_at": now_dt.isoformat(),
            "recent_gaps_seconds": list(state["gaps_s"]),
        }

    @fastapi_app.get("/health/keepalive")
    async def health_keepalive(request: Request) -> dict[str, Any]:
        """Read-only keep-alive telemetry: last-hour pings, longest gap, and uptime."""
        state = request.app.state.boot_state
        now_mono = time.monotonic()
        cutoff = now_mono - 3600.0
        pings_last_hour = sum(1 for ts in state["hits_mono"] if ts >= cutoff)
        gaps = list(state["gaps_s"])
        longest_gap = max(gaps) if gaps else round(max(0.0, now_mono - state["started_mono"]), 3)
        last_at = state["last_health_at"]
        return {
            "status": "ok",
            "boot_id": state["boot_id"],
            "started_at": state["started_at"].isoformat(),
            "last_health_at": last_at.isoformat() if last_at is not None else None,
            "uptime_seconds": round(max(0.0, now_mono - state["started_mono"]), 3),
            "pings_last_hour": pings_last_hour,
            "longest_gap_seconds": longest_gap,
        }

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
