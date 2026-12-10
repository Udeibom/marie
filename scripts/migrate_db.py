"""Database migration and startup schema verification helper.

Usage:
  1. Manual (Supabase SQL Editor):
     Paste the contents of `database/migrations/0001_init.sql` into the
     Supabase Dashboard SQL Editor and execute it.

  2. Supabase Management API (requires a temporary Personal Access Token):
     SUPABASE_ACCESS_TOKEN=... python scripts/migrate_db.py --apply

  3. Schema verification check (uses SUPABASE_URL & SUPABASE_SERVICE_ROLE_KEY):
     python scripts/migrate_db.py --check

  Note: 0001_init.sql uses `IF NOT EXISTS` so re-reading/re-applying on an
  already-migrated database succeeds safely without modifying existing data.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
MIGRATION_PATH = REPO_ROOT / "database" / "migrations" / "0001_init.sql"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db import Database, DatabaseError, SchemaError  # noqa: E402


def extract_project_ref(supabase_url: str) -> str:
    """Extract the Supabase project ref from `https://<ref>.supabase.co`."""
    parsed = urlparse(supabase_url.strip())
    host = parsed.netloc.split(":")[0]
    if not host or "." not in host:
        raise ValueError(f"Cannot extract Supabase project ref from URL: {supabase_url!r}")
    return host.split(".")[0]


def apply_migration_via_management_api(
    *,
    supabase_url: str,
    access_token: str,
    sql_path: Path = MIGRATION_PATH,
) -> None:
    """Apply SQL migration through Supabase Management API database query endpoint."""
    project_ref = extract_project_ref(supabase_url)
    sql_text = sql_path.read_text(encoding="utf-8")
    endpoint = f"https://api.supabase.com/v1/projects/{project_ref}/database/query"

    with httpx.Client(timeout=30.0) as client:
        response = client.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {access_token.strip()}",
                "Content-Type": "application/json",
            },
            json={"query": sql_text},
        )
    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"Supabase migration failed (HTTP {response.status_code}): {response.text[:300]}"
        )


async def check_schema() -> None:
    """Verify all required tables exist using configured Supabase credentials."""
    settings = get_settings()
    db = await Database.connect(settings)
    try:
        await db.verify_schema()
        await db.ping()
    finally:
        await db.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply or verify the Paris-World Supabase database schema."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply database/migrations/0001_init.sql via Supabase Management API (uses SUPABASE_ACCESS_TOKEN env).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify all required tables exist in the configured Supabase database.",
    )
    parser.add_argument(
        "--sql-file",
        type=Path,
        default=MIGRATION_PATH,
        help="Path to SQL migration file (defaults to database/migrations/0001_init.sql).",
    )
    args = parser.parse_args()

    if not args.apply and not args.check:
        args.check = True

    settings = get_settings()

    if args.apply:
        token = os.environ.get("SUPABASE_ACCESS_TOKEN", "").strip()
        if not token:
            print(
                "Error: SUPABASE_ACCESS_TOKEN environment variable is required for --apply.",
                file=sys.stderr,
            )
            return 2
        if not settings.SUPABASE_URL.strip():
            print("Error: SUPABASE_URL must be configured.", file=sys.stderr)
            return 2
        apply_migration_via_management_api(
            supabase_url=settings.SUPABASE_URL,
            access_token=token,
            sql_path=args.sql_file,
        )
        print(f"Applied migration: {args.sql_file.name}")

    if args.check:
        try:
            asyncio.run(check_schema())
        except (SchemaError, DatabaseError) as exc:
            print(f"Schema check failed: {exc}", file=sys.stderr)
            return 1
        print("Schema check passed: all 7 tables present.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
