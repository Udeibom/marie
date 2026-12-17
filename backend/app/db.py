"""Supabase database client, startup schema check, and parameterised query helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

import httpx
from postgrest.exceptions import APIError
from supabase import AsyncClient, create_async_client
from supabase.client import AsyncClientOptions

from app.config import Settings, get_settings

REQUIRED_TABLES: tuple[str, ...] = (
    "callers",
    "web_sessions",
    "call_sessions",
    "french_notes",
    "daily_pulses",
    "browser_events",
    "outbound_attempts",
)

_SUPPORTED_OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "is"}


class DatabaseError(Exception):
    """Raised when a database connection or query operation fails."""


class SchemaError(DatabaseError):
    """Raised at startup when required database tables are missing."""


@dataclass(frozen=True)
class OutboundAttemptResult:
    """Result of the transaction-style outbound-attempt check and insert."""

    allowed: bool
    reason: str | None = None
    attempt_id: int | None = None
    phone_hourly_count: int = 0
    phone_daily_count: int = 0
    session_daily_count: int = 0
    ip_daily_count: int = 0


def _apply_filters(
    query: Any,
    filters: dict[str, Any] | None = None,
    operators: Sequence[tuple[str, str, Any]] | None = None,
) -> Any:
    """Apply parameterised PostgREST equality and comparison filters."""
    if filters:
        for column, value in filters.items():
            if value is None:
                query = query.is_(column, "null")
            else:
                query = query.eq(column, value)

    if operators:
        for column, op, value in operators:
            if op not in _SUPPORTED_OPERATORS:
                raise ValueError(f"Unsupported filter operator: {op}")
            if op == "in":
                query = query.in_(column, list(value))
            elif op == "is":
                query = query.is_(column, value)
            else:
                query = getattr(query, op)(column, value)

    return query


def _is_missing_table_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    message = str(exc)
    return (
        code in {"PGRST205", "42P01"}
        or "Could not find the table" in message
        or "does not exist" in message
    )


class Database:
    """Thin async wrapper over Supabase PostgREST for parameterised CRUD helpers."""

    def __init__(
        self,
        client: AsyncClient | Any,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client = client
        self._http_client = http_client

    @classmethod
    async def connect(cls, settings: Settings | None = None) -> "Database":
        """Create a Database instance from `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`."""
        resolved = settings or get_settings()
        url = resolved.SUPABASE_URL.strip()
        key = resolved.SUPABASE_SERVICE_ROLE_KEY.strip()
        if not url or not key:
            raise DatabaseError(
                "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured"
            )
        http_client = httpx.AsyncClient(http2=False, timeout=15.0)
        client = await create_async_client(
            url,
            key,
            options=AsyncClientOptions(httpx_client=http_client),
        )
        return cls(client, http_client=http_client)

    async def close(self) -> None:
        """Close the underlying PostgREST HTTP session if initialized."""
        postgrest = getattr(self.client, "_postgrest", None)
        if postgrest is not None and hasattr(postgrest, "aclose"):
            await postgrest.aclose()
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()

    async def verify_schema(
        self,
        required_tables: Sequence[str] = REQUIRED_TABLES,
    ) -> None:
        """Verify all required tables exist, raising SchemaError immediately if any are missing."""
        missing: list[str] = []
        for table in required_tables:
            try:
                await self.client.table(table).select("*").limit(0).execute()
            except APIError as exc:
                if _is_missing_table_error(exc):
                    missing.append(table)
                else:
                    raise DatabaseError(
                        f"Database schema check failed on table '{table}': {exc.message or exc}"
                    ) from exc
            except Exception as exc:
                if _is_missing_table_error(exc):
                    missing.append(table)
                else:
                    raise DatabaseError(
                        f"Database schema check failed on table '{table}': {exc}"
                    ) from exc

        if missing:
            raise SchemaError(
                "Missing required database tables: "
                + ", ".join(missing)
                + ". Apply the SQL files in database/migrations/ (in order) before starting the backend."
            )

    async def ping(self) -> bool:
        """Run a trivial query (used for health checks and Supabase keep-alive)."""
        try:
            await self.client.table("daily_pulses").select("paris_date").limit(1).execute()
            return True
        except Exception as exc:
            raise DatabaseError(f"Database ping failed: {exc}") from exc

    async def select(
        self,
        table: str,
        *,
        columns: str = "*",
        filters: dict[str, Any] | None = None,
        operators: Sequence[tuple[str, str, Any]] | None = None,
        order_by: str | None = None,
        desc: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Select matching rows using parameterised filters."""
        try:
            query = self.client.table(table).select(columns)
            query = _apply_filters(query, filters=filters, operators=operators)
            if order_by:
                query = query.order(order_by, desc=desc)
            if limit is not None:
                query = query.limit(limit)
            response = await query.execute()
            return list(response.data or [])
        except Exception as exc:
            raise DatabaseError(f"Select failed on '{table}': {exc}") from exc

    async def select_one(
        self,
        table: str,
        *,
        columns: str = "*",
        filters: dict[str, Any] | None = None,
        operators: Sequence[tuple[str, str, Any]] | None = None,
        order_by: str | None = None,
        desc: bool = False,
    ) -> dict[str, Any] | None:
        """Select a single matching row or None."""
        rows = await self.select(
            table,
            columns=columns,
            filters=filters,
            operators=operators,
            order_by=order_by,
            desc=desc,
            limit=1,
        )
        return rows[0] if rows else None

    async def count(
        self,
        table: str,
        *,
        filters: dict[str, Any] | None = None,
        operators: Sequence[tuple[str, str, Any]] | None = None,
    ) -> int:
        """Return exact row count for matching rows."""
        try:
            query = self.client.table(table).select("*", count="exact", head=True)
            query = _apply_filters(query, filters=filters, operators=operators)
            response = await query.execute()
            if response.count is not None:
                return int(response.count)
            return len(response.data or [])
        except Exception as exc:
            raise DatabaseError(f"Count failed on '{table}': {exc}") from exc

    async def insert(
        self,
        table: str,
        data: dict[str, Any] | list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Insert one or more rows and return the inserted rows."""
        try:
            response = await self.client.table(table).insert(data).execute()
            return list(response.data or [])
        except Exception as exc:
            raise DatabaseError(f"Insert failed on '{table}': {exc}") from exc

    async def insert_one(
        self,
        table: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        """Insert one row and return it."""
        rows = await self.insert(table, data)
        if not rows:
            raise DatabaseError(f"Insert on '{table}' returned no row")
        return rows[0]

    async def update(
        self,
        table: str,
        values: dict[str, Any],
        *,
        filters: dict[str, Any] | None = None,
        operators: Sequence[tuple[str, str, Any]] | None = None,
        allow_all: bool = False,
    ) -> list[dict[str, Any]]:
        """Update rows matching filters and return updated rows."""
        if not filters and not operators and not allow_all:
            raise ValueError("Refusing to update without filters unless allow_all=True")
        try:
            query = self.client.table(table).update(values)
            query = _apply_filters(query, filters=filters, operators=operators)
            response = await query.execute()
            return list(response.data or [])
        except Exception as exc:
            raise DatabaseError(f"Update failed on '{table}': {exc}") from exc

    async def upsert(
        self,
        table: str,
        data: dict[str, Any] | list[dict[str, Any]],
        *,
        on_conflict: str,
        ignore_duplicates: bool = False,
    ) -> list[dict[str, Any]]:
        """Upsert one or more rows with explicit conflict target."""
        try:
            response = await (
                self.client.table(table)
                .upsert(
                    data,
                    on_conflict=on_conflict,
                    ignore_duplicates=ignore_duplicates,
                )
                .execute()
            )
            return list(response.data or [])
        except Exception as exc:
            raise DatabaseError(f"Upsert failed on '{table}': {exc}") from exc

    async def delete(
        self,
        table: str,
        *,
        filters: dict[str, Any] | None = None,
        operators: Sequence[tuple[str, str, Any]] | None = None,
        allow_all: bool = False,
    ) -> list[dict[str, Any]]:
        """Delete rows matching filters and return deleted rows."""
        if not filters and not operators and not allow_all:
            raise ValueError("Refusing to delete without filters unless allow_all=True")
        try:
            query = self.client.table(table).delete()
            query = _apply_filters(query, filters=filters, operators=operators)
            response = await query.execute()
            return list(response.data or [])
        except Exception as exc:
            raise DatabaseError(f"Delete failed on '{table}': {exc}") from exc

    async def check_and_record_outbound_attempt(
        self,
        *,
        phone_hash: str,
        session_id: str | None = None,
        ip_hash: str | None = None,
        phone_hourly_limit: int = 3,
        phone_daily_limit: int = 6,
        session_daily_limit: int = 5,
        ip_daily_limit: int = 10,
        now: datetime | None = None,
    ) -> OutboundAttemptResult:
        """Record an outbound attempt, verify rate limits, and roll back if exceeded.

        Because Supabase PostgREST runs over HTTP rather than a persistent SQL
        transaction, this inserts first and deletes the inserted attempt row on
        limit breach so concurrent bursts cannot slip past a naive read-then-write.
        """
        current_time = now or datetime.now(timezone.utc)
        hour_ago = (current_time - timedelta(hours=1)).isoformat()
        day_ago = (current_time - timedelta(hours=24)).isoformat()

        payload: dict[str, Any] = {
            "phone_hash": phone_hash,
            "session_id": session_id,
            "ip_hash": ip_hash,
        }
        inserted = await self.insert_one("outbound_attempts", payload)
        attempt_id = inserted.get("id")

        try:
            phone_hourly = await self.count(
                "outbound_attempts",
                filters={"phone_hash": phone_hash},
                operators=[("created_at", "gte", hour_ago)],
            )
            phone_daily = await self.count(
                "outbound_attempts",
                filters={"phone_hash": phone_hash},
                operators=[("created_at", "gte", day_ago)],
            )

            session_daily = 0
            if session_id:
                session_daily = await self.count(
                    "outbound_attempts",
                    filters={"session_id": session_id},
                    operators=[("created_at", "gte", day_ago)],
                )

            ip_daily = 0
            if ip_hash:
                ip_daily = await self.count(
                    "outbound_attempts",
                    filters={"ip_hash": ip_hash},
                    operators=[("created_at", "gte", day_ago)],
                )

            exceeded_reason: str | None = None
            if phone_hourly > phone_hourly_limit:
                exceeded_reason = "phone_hourly_limit"
            elif phone_daily > phone_daily_limit:
                exceeded_reason = "phone_daily_limit"
            elif session_id and session_daily > session_daily_limit:
                exceeded_reason = "session_daily_limit"
            elif ip_hash and ip_daily > ip_daily_limit:
                exceeded_reason = "ip_daily_limit"

            if exceeded_reason is not None:
                if attempt_id is not None:
                    await self.delete("outbound_attempts", filters={"id": attempt_id})
                return OutboundAttemptResult(
                    allowed=False,
                    reason=exceeded_reason,
                    attempt_id=None,
                    phone_hourly_count=max(0, phone_hourly - 1),
                    phone_daily_count=max(0, phone_daily - 1),
                    session_daily_count=max(0, session_daily - 1) if session_id else 0,
                    ip_daily_count=max(0, ip_daily - 1) if ip_hash else 0,
                )

            return OutboundAttemptResult(
                allowed=True,
                attempt_id=attempt_id,
                phone_hourly_count=phone_hourly,
                phone_daily_count=phone_daily,
                session_daily_count=session_daily,
                ip_daily_count=ip_daily,
            )
        except Exception:
            if attempt_id is not None:
                try:
                    await self.delete("outbound_attempts", filters={"id": attempt_id})
                except Exception:
                    pass
            raise
