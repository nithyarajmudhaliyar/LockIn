"""Local SQLite storage layer and schema management for LockIn."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3

from lockin.models import ValidationError

_UTC_ZERO = timedelta(0)

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS focus_sessions (
        session_id TEXT PRIMARY KEY,
        status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'COMPLETED', 'OVERRIDDEN')),
        duration_sec INTEGER NOT NULL CHECK (duration_sec > 0),
        started_at TEXT NOT NULL,
        ends_at TEXT NOT NULL,
        max_passes INTEGER NOT NULL DEFAULT 2 CHECK (max_passes >= 0),
        passes_used INTEGER NOT NULL DEFAULT 0 CHECK (passes_used >= 0 AND passes_used <= max_passes),
        override_reason TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS allowlist_rules (
        rule_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES focus_sessions(session_id) ON DELETE CASCADE,
        target_type TEXT NOT NULL CHECK (target_type IN ('APP', 'PWA', 'TAB_URL', 'DOMAIN')),
        target_value TEXT NOT NULL,
        display_name TEXT NOT NULL,
        UNIQUE (session_id, target_type, target_value)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS emergency_passes (
        pass_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES focus_sessions(session_id) ON DELETE CASCADE,
        request_id TEXT NOT NULL,
        target_domain TEXT,
        target_bundle_id TEXT,
        started_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'EXPIRED', 'EXTENDED')),
        override_reason TEXT,
        CHECK (target_domain IS NOT NULL OR target_bundle_id IS NOT NULL),
        UNIQUE (session_id, request_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS session_events (
        event_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES focus_sessions(session_id) ON DELETE CASCADE,
        event_type TEXT NOT NULL CHECK (
            event_type IN (
                'BLOCKED_APP',
                'BLOCKED_TAB',
                'PASS_STARTED',
                'PASS_EXPIRED',
                'REDIRECT_TIMED',
                'OVERRIDE_USED'
            )
        ),
        target_label TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_focus_sessions_status ON focus_sessions(status)",
    "CREATE INDEX IF NOT EXISTS idx_focus_sessions_started_at ON focus_sessions(started_at)",
    "CREATE INDEX IF NOT EXISTS idx_allowlist_rules_session_id ON allowlist_rules(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_emergency_passes_session_id ON emergency_passes(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_emergency_passes_status ON emergency_passes(status)",
    "CREATE INDEX IF NOT EXISTS idx_session_events_session_id ON session_events(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_session_events_created_at ON session_events(created_at)",
)


def default_db_path() -> Path:
    """Return the default owner-private SQLite database path on macOS."""
    return Path.home() / "Library" / "Application Support" / "LockIn" / "focus.db"


def _require_utc_datetime(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValidationError(f"{field_name} must be a timezone-aware UTC datetime.")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset != _UTC_ZERO:
        raise ValidationError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value


def _parse_iso_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError(f"Stored timestamp must be timezone-aware: {value!r}")
    return parsed.astimezone(timezone.utc)


class Database:
    """Manages local SQLite connections, permissions, schema, and transactions."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = (
            Path(db_path).expanduser() if db_path is not None else default_db_path()
        )

    def _ensure_secure_paths(self) -> None:
        parent = self.db_path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(parent, 0o700)

        if not self.db_path.exists():
            fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
        os.chmod(self.db_path, 0o600)

    def _enforce_sidecar_permissions(self) -> None:
        for suffix in ("-wal", "-shm"):
            sidecar = self.db_path.with_name(f"{self.db_path.name}{suffix}")
            if sidecar.exists():
                os.chmod(sidecar, 0o600)

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        self._ensure_secure_paths()
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA journal_mode = WAL;")
        if read_only:
            conn.execute("PRAGMA query_only = ON;")
        self._enforce_sidecar_permissions()
        return conn

    def initialize(self) -> None:
        """Create schema tables and indexes atomically if they do not yet exist."""
        with self.write_transaction() as conn:
            for statement in _SCHEMA_STATEMENTS:
                conn.execute(statement)

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a read-only SQLite connection and close it on exit."""
        conn = self._connect(read_only=True)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside an explicit BEGIN IMMEDIATE transaction."""
        conn = self._connect(read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            self._enforce_sidecar_permissions()
            conn.close()

    def purge_old_events(
        self,
        retention_days: int = 30,
        now: datetime | None = None,
    ) -> int:
        """Delete session_events strictly older than retention_days and return count."""
        if (
            isinstance(retention_days, bool)
            or not isinstance(retention_days, int)
            or retention_days < 0
        ):
            raise ValidationError("retention_days must be a non-negative integer.")

        reference = (
            datetime.now(timezone.utc)
            if now is None
            else _require_utc_datetime(now, "now")
        )
        cutoff = reference - timedelta(days=retention_days)

        with self.write_transaction() as conn:
            rows = conn.execute(
                "SELECT event_id, created_at FROM session_events"
            ).fetchall()
            expired_ids = [
                (row["event_id"],)
                for row in rows
                if _parse_iso_utc(row["created_at"]) < cutoff
            ]
            if not expired_ids:
                return 0
            conn.executemany(
                "DELETE FROM session_events WHERE event_id = ?",
                expired_ids,
            )
            return len(expired_ids)
