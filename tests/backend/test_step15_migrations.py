"""Migration helper behaviour (roadmap steps 0.5 and 0.6)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import migrate_db  # noqa: E402


def test_migration_files_are_listed_in_numeric_order(tmp_path: Path) -> None:
    for name in ("0003_world.sql", "0001_init.sql", "0002_kill_switch.sql", "notes.txt", "0010_late.sql"):
        (tmp_path / name).write_text("select 1;", encoding="utf-8")
    names = [p.name for p in migrate_db.migration_files(tmp_path)]
    assert names == ["0001_init.sql", "0002_kill_switch.sql", "0003_world.sql", "0010_late.sql"]


def test_real_migrations_directory_starts_with_init_and_kill_switch() -> None:
    names = [p.name for p in migrate_db.migration_files()]
    assert names[0] == "0001_init.sql"
    assert "0002_kill_switch.sql" in names
    assert names == sorted(names)


def test_kill_switch_migration_creates_table_with_rls_and_seed_row() -> None:
    sql = (REPO_ROOT / "database" / "migrations" / "0002_kill_switch.sql").read_text(encoding="utf-8").lower()
    assert "create table if not exists kill_switch" in sql
    assert "enable row level security" in sql
    assert "on conflict" in sql  # seed row must be re-runnable


def test_world_migration_adds_events_column_idempotently() -> None:
    sql = (REPO_ROOT / "database" / "migrations" / "0003_world.sql").read_text(encoding="utf-8").lower()
    assert "alter table daily_pulses" in sql
    assert "add column if not exists events jsonb" in sql


def test_apply_all_runs_each_file_in_order(monkeypatch, tmp_path: Path) -> None:
    for name in ("0002_b.sql", "0001_a.sql"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    applied: list[str] = []

    def _fake_apply(*, supabase_url: str, access_token: str, sql_path: Path) -> None:
        applied.append(sql_path.name)

    monkeypatch.setattr(migrate_db, "apply_migration_via_management_api", _fake_apply)
    result = migrate_db.apply_all_migrations(
        supabase_url="https://abc.supabase.co", access_token="t", directory=tmp_path
    )
    assert applied == ["0001_a.sql", "0002_b.sql"]
    assert result == applied


def test_post_init_tables_grant_least_privilege_to_service_role_with_rls_enabled() -> None:
    checks = {
        "0002_kill_switch.sql": "grant select on table public.kill_switch to service_role;",
        "0004_relationships.sql": "grant select, insert, update, delete on table public.relationships to service_role;",
        "0005_caller_threads.sql": "grant select, insert, update, delete on table public.caller_threads to service_role;",
    }
    grants_sql = (REPO_ROOT / "database" / "migrations" / "0006_service_role_grants.sql").read_text(encoding="utf-8").lower()
    for filename, expected_grant in checks.items():
        sql = (REPO_ROOT / "database" / "migrations" / filename).read_text(encoding="utf-8").lower()
        assert "enable row level security" in sql
        assert "disable row level security" not in sql
        assert expected_grant in sql
        assert expected_grant in grants_sql
        assert "to anon" not in sql
        assert "to authenticated" not in sql
    assert "disable row level security" not in grants_sql
    assert "to anon" not in grants_sql
    assert "to authenticated" not in grants_sql
