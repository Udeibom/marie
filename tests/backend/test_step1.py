"""Step 1 tests: configuration validation, health check, errors, CORS, SPA, logging."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import Settings, clear_settings_cache, read_kill_switch_env
from app.main import AppError, create_app, mask_phone


def _valid_production_kwargs() -> dict[str, object]:
    return {
        "APP_ENV": "production",
        "APP_SECRET_KEY": "super-secret-key",
        "PUBLIC_BASE_URL": "https://example.hf.space/",
        "TWILIO_ACCOUNT_SID": "AC1234567890",
        "TWILIO_AUTH_TOKEN": "twilio-token",
        "TWILIO_PHONE_NUMBER": "+15551234567",
        "GEMINI_API_KEY": "gemini-key",
        "SUPABASE_URL": "https://proj.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "service-role-key",
    }


def test_config_derives_public_host_and_normalizes_base_url() -> None:
    settings = Settings(
        APP_ENV="development",
        PUBLIC_BASE_URL="https://marie-paris.hf.space/",
        PUBLIC_HOST="",
    )
    assert settings.PUBLIC_BASE_URL == "https://marie-paris.hf.space"
    assert settings.PUBLIC_HOST == "marie-paris.hf.space"


def test_config_keeps_explicit_public_host() -> None:
    settings = Settings(
        APP_ENV="development",
        PUBLIC_BASE_URL="https://marie-paris.hf.space",
        PUBLIC_HOST="custom.example.com",
    )
    assert settings.PUBLIC_HOST == "custom.example.com"


@pytest.mark.parametrize(
    "missing_field",
    [
        "APP_SECRET_KEY",
        "PUBLIC_BASE_URL",
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "TWILIO_PHONE_NUMBER",
        "GEMINI_API_KEY",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
    ],
)
def test_production_refuses_missing_required_value(missing_field: str) -> None:
    kwargs = _valid_production_kwargs()
    kwargs[missing_field] = ""
    with pytest.raises(ValueError, match=missing_field):
        Settings(**kwargs)


def test_production_refuses_skip_twilio_signature() -> None:
    kwargs = _valid_production_kwargs()
    kwargs["SKIP_TWILIO_SIGNATURE"] = True
    with pytest.raises(ValueError, match="SKIP_TWILIO_SIGNATURE"):
        Settings(**kwargs)


def test_production_succeeds_with_all_required_values() -> None:
    settings = Settings(**_valid_production_kwargs())
    assert settings.is_production is True
    assert settings.PUBLIC_HOST == "example.hf.space"


def test_read_kill_switch_env(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_settings_cache()
    monkeypatch.setenv("KILL_SWITCH", "true")
    assert read_kill_switch_env() is True
    monkeypatch.setenv("KILL_SWITCH", "false")
    assert read_kill_switch_env() is False
    clear_settings_cache()


def test_health_endpoint_returns_status_and_db() -> None:
    app = create_app(Settings(APP_ENV="development"))
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body1 = resp.json()
    assert body1["status"] == "ok"
    assert body1["db"] is False

    app.state.db_ready = True
    resp2 = client.get("/health")
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["status"] == "ok"
    assert body2["db"] is True


def test_uniform_error_format() -> None:
    app = create_app(
        Settings(APP_ENV="development"),
        frontend_dist_dir=Path("/nonexistent-frontend-dist"),
    )

    @app.get("/boom-app")
    async def boom_app() -> None:
        raise AppError(400, "bad_input", "Invalid phone number")

    @app.get("/boom-http")
    async def boom_http() -> None:
        raise HTTPException(status_code=403, detail="Forbidden")

    @app.get("/boom-unhandled")
    async def boom_unhandled() -> None:
        raise RuntimeError("secret-leak-must-not-appear")

    client = TestClient(app, raise_server_exceptions=False)

    r_404 = client.get("/api/does-not-exist")
    assert r_404.status_code == 404
    assert set(r_404.json()["error"].keys()) == {"code", "message"}

    r_app = client.get("/boom-app")
    assert r_app.status_code == 400
    assert r_app.json() == {"error": {"code": "bad_input", "message": "Invalid phone number"}}

    r_http = client.get("/boom-http")
    assert r_http.status_code == 403
    assert r_http.json() == {"error": {"code": "http_403", "message": "Forbidden"}}

    r_500 = client.get("/boom-unhandled")
    assert r_500.status_code == 500
    assert r_500.json() == {"error": {"code": "internal_error", "message": "Internal server error"}}
    assert "secret-leak" not in r_500.text


def test_cors_enabled_only_in_development() -> None:
    dev_app = create_app(Settings(APP_ENV="development"))
    dev_client = TestClient(dev_app)
    r_dev = dev_client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r_dev.headers.get("access-control-allow-origin") == "http://localhost:5173"

    r_other = dev_client.options(
        "/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in r_other.headers

    prod_app = create_app(Settings(**_valid_production_kwargs()))
    prod_client = TestClient(prod_app)
    r_prod = prod_client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert "access-control-allow-origin" not in r_prod.headers


def test_spa_static_mount_and_fallback(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>Paris-World</body></html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('ok');", encoding="utf-8")

    app = create_app(Settings(APP_ENV="development"), frontend_dist_dir=dist)
    client = TestClient(app)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Paris-World" in r_root.text

    r_asset = client.get("/assets/app.js")
    assert r_asset.status_code == 200
    assert "console.log" in r_asset.text

    r_spa = client.get("/notebook/archive")
    assert r_spa.status_code == 200
    assert "Paris-World" in r_spa.text

    r_api = client.get("/api/nonexistent")
    assert r_api.status_code == 404
    assert r_api.json() == {"error": {"code": "not_found", "message": "Not found"}}


def test_mask_phone_helper() -> None:
    assert mask_phone("+2348012341234") == "+23480****1234"
    assert mask_phone("+15551234567") == "+15551****4567"
    assert mask_phone("anonymous") == "anonymous"
    assert mask_phone("") == ""
    assert mask_phone(None) == ""
    assert mask_phone("1234") == "****"


async def test_pytest_asyncio_works(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        logging.getLogger("app.test").info("masked=%s", mask_phone("+2348012341234"))
    assert "+23480****1234" in caplog.text
    assert "+2348012341234" not in caplog.text
