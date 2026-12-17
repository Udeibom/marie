"""Step 22 tests: cold start boot tracking, keepalive endpoint, and GitHub workflow (phase 9)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def _hermetic_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        SUPABASE_URL="",
        SUPABASE_SERVICE_ROLE_KEY="",
        GEMINI_API_KEY="",
    )


def test_health_exposes_boot_tracking_and_logs_cold_start(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(_hermetic_settings())
    with caplog.at_level(logging.INFO, logger="app.main"):
        with TestClient(app) as client:
            r1 = client.get("/health")
            r2 = client.get("/health")

    assert r1.status_code == 200
    assert r2.status_code == 200

    b1 = r1.json()
    b2 = r2.json()
    assert b1["status"] == "ok"
    assert b1["db"] is False
    assert b1["boot_id"]
    assert b1["boot_id"] == b2["boot_id"]
    assert b1["started_at"] == b2["started_at"]
    assert b1["last_health_at"]
    assert b2["last_health_at"] >= b1["last_health_at"]
    assert len(b2["recent_gaps_seconds"]) == 2

    cold_logs = [rec.getMessage() for rec in caplog.records if "COLD_START" in rec.getMessage()]
    assert len(cold_logs) == 1
    assert b1["boot_id"] in cold_logs[0]


def test_health_keepalive_reports_stats_without_recording_a_ping() -> None:
    app = create_app(_hermetic_settings())
    with TestClient(app) as client:
        # Before any /health hit
        k0 = client.get("/health/keepalive").json()
        assert k0["pings_last_hour"] == 0
        assert k0["last_health_at"] is None
        assert k0["uptime_seconds"] >= 0.0

        client.get("/health")
        client.get("/health")

        k1 = client.get("/health/keepalive").json()
        k2 = client.get("/health/keepalive").json()
        assert k1["boot_id"] == k0["boot_id"]
        assert k1["pings_last_hour"] == 2
        assert k2["pings_last_hour"] == 2  # keepalive is read-only
        assert k1["longest_gap_seconds"] >= 0.0
        assert k1["last_health_at"] is not None


def test_keepalive_workflow_uses_5min_cron_and_20s_retry() -> None:
    wf = (REPO_ROOT / ".github" / "workflows" / "keepalive.yml").read_text(encoding="utf-8")
    assert "*/5 * * * *" in wf
    assert "sleep 20" in wf
    assert "needs: ping" in wf
    assert "if: failure()" in wf
    assert "exit 1" in wf


def test_twilio_cold_start_doc_covers_twiml_bin_fallback() -> None:
    doc = (REPO_ROOT / "docs" / "TWILIO_COLD_START.md").read_text(encoding="utf-8")
    assert "<Redirect" in doc
    assert "/api/twilio/inbound" in doc
    assert "Primary handler fails" in doc
