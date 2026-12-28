"""Unit tests for LockIn SQLite storage layer and schema constraints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import stat

import pytest

from lockin.models import ValidationError
from lockin.storage import Database, default_db_path


def _utc(hour: int = 10, minute: int = 0) -> datetime:
    return datetime(2026, 12, 27, hour, minute, tzinfo=timezone.utc)


def _insert_session(
    conn: sqlite3.Connection,
    session_id: str = "sess-1",
    *,
    status: str = "ACTIVE",
    duration_sec: int = 3600,
    max_passes: int = 2,
    passes_used: int = 0,
) -> None:
    start = _utc()
    end = start + timedelta(seconds=duration_sec)
    conn.execute(
        """
        INSERT INTO focus_sessions (
            session_id, status, duration_sec, started_at, ends_at,
            max_passes, passes_used, override_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            status,
            duration_sec,
            start.isoformat(),
            end.isoformat(),
            max_passes,
            passes_used,
            None,
        ),
    )


def _new_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "LockIn" / "focus.db")
    db.initialize()
    return db


def test_default_db_path() -> None:
    assert default_db_path() == (
        Path.home() / "Library" / "Application Support" / "LockIn" / "focus.db"
    )


def test_schema_creation_and_pragmas(tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    # initialize() must be idempotent.
    db.initialize()

    with db.read_connection() as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {
            "focus_sessions",
            "allowlist_rules",
            "emergency_passes",
            "session_events",
        }.issubset(tables)

        indexes = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert {
            "idx_focus_sessions_status",
            "idx_focus_sessions_started_at",
            "idx_allowlist_rules_session_id",
            "idx_emergency_passes_session_id",
            "idx_emergency_passes_status",
            "idx_session_events_session_id",
            "idx_session_events_created_at",
        }.issubset(indexes)

        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_read_connection_is_read_only(tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with db.read_connection() as conn:
        with pytest.raises(sqlite3.OperationalError):
            _insert_session(conn)


def test_file_and_parent_directory_permissions(tmp_path: Path) -> None:
    db_path = tmp_path / "private_dir" / "focus.db"
    db = Database(db_path)
    db.initialize()

    assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(f"{db_path.name}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600


def test_foreign_key_enforcement_and_cascade_delete(tmp_path: Path) -> None:
    db = _new_db(tmp_path)

    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO allowlist_rules (
                    rule_id, session_id, target_type, target_value, display_name
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("rule-orphan", "missing-session", "APP", "com.microsoft.VSCode", "VS Code"),
            )

    with db.write_transaction() as conn:
        _insert_session(conn, "sess-1")
        conn.execute(
            """
            INSERT INTO allowlist_rules (
                rule_id, session_id, target_type, target_value, display_name
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("rule-1", "sess-1", "APP", "com.microsoft.VSCode", "VS Code"),
        )
        conn.execute(
            """
            INSERT INTO emergency_passes (
                pass_id, session_id, request_id, target_domain, target_bundle_id,
                started_at, expires_at, status, override_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pass-1",
                "sess-1",
                "req-1",
                "mail.google.com",
                None,
                _utc(10, 5).isoformat(),
                _utc(10, 10).isoformat(),
                "ACTIVE",
                None,
            ),
        )
        conn.execute(
            """
            INSERT INTO session_events (
                event_id, session_id, event_type, target_label, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("evt-1", "sess-1", "PASS_STARTED", "mail.google.com", _utc(10, 5).isoformat()),
        )

    with db.write_transaction() as conn:
        conn.execute("DELETE FROM focus_sessions WHERE session_id = ?", ("sess-1",))

    with db.read_connection() as conn:
        for table in ("focus_sessions", "allowlist_rules", "emergency_passes", "session_events"):
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count == 0


def test_db_level_constraints(tmp_path: Path) -> None:
    db = _new_db(tmp_path)

    # passes_used > max_passes
    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            _insert_session(conn, "sess-bad-passes", max_passes=2, passes_used=3)

    # duration_sec <= 0
    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            _insert_session(conn, "sess-bad-dur", duration_sec=0)

    # invalid session status
    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            _insert_session(conn, "sess-bad-status", status="PAUSED")

    # Seed one valid session for child constraint checks.
    with db.write_transaction() as conn:
        _insert_session(conn, "sess-1")
        conn.execute(
            """
            INSERT INTO allowlist_rules (
                rule_id, session_id, target_type, target_value, display_name
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("rule-1", "sess-1", "DOMAIN", "leetcode.com", "LeetCode"),
        )
        conn.execute(
            """
            INSERT INTO emergency_passes (
                pass_id, session_id, request_id, target_domain, target_bundle_id,
                started_at, expires_at, status, override_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pass-1",
                "sess-1",
                "req-1",
                "mail.google.com",
                None,
                _utc(10, 5).isoformat(),
                _utc(10, 10).isoformat(),
                "ACTIVE",
                None,
            ),
        )

    # Duplicate (session_id, target_type, target_value)
    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO allowlist_rules (
                    rule_id, session_id, target_type, target_value, display_name
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("rule-2", "sess-1", "DOMAIN", "leetcode.com", "LeetCode Duplicate"),
            )

    # Duplicate (session_id, request_id)
    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO emergency_passes (
                    pass_id, session_id, request_id, target_domain, target_bundle_id,
                    started_at, expires_at, status, override_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "pass-2",
                    "sess-1",
                    "req-1",
                    "calendar.google.com",
                    None,
                    _utc(10, 12).isoformat(),
                    _utc(10, 17).isoformat(),
                    "ACTIVE",
                    None,
                ),
            )

    # Both target_domain and target_bundle_id NULL
    with pytest.raises(sqlite3.IntegrityError):
        with db.write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO emergency_passes (
                    pass_id, session_id, request_id, target_domain, target_bundle_id,
                    started_at, expires_at, status, override_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "pass-3",
                    "sess-1",
                    "req-3",
                    None,
                    None,
                    _utc(10, 12).isoformat(),
                    _utc(10, 17).isoformat(),
                    "ACTIVE",
                    None,
                ),
            )


def test_write_transaction_atomic_rollback(tmp_path: Path) -> None:
    db = _new_db(tmp_path)

    with pytest.raises(RuntimeError, match="simulated failure"):
        with db.write_transaction() as conn:
            _insert_session(conn, "sess-rollback")
            conn.execute(
                """
                INSERT INTO allowlist_rules (
                    rule_id, session_id, target_type, target_value, display_name
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("rule-rollback", "sess-rollback", "APP", "com.microsoft.VSCode", "VS Code"),
            )
            raise RuntimeError("simulated failure")

    with db.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM focus_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM allowlist_rules").fetchone()[0] == 0


def test_purge_old_events(tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    now = _utc(10, 0)
    exact_cutoff = now - timedelta(days=30)
    old_plus = now - timedelta(days=31)
    old_z = (now - timedelta(days=45)).isoformat().replace("+00:00", "Z")
    recent = now - timedelta(days=5)

    with db.write_transaction() as conn:
        _insert_session(conn, "sess-1")
        events = [
            ("evt-old-plus", "sess-1", "BLOCKED_TAB", "youtube.com", old_plus.isoformat()),
            ("evt-old-z", "sess-1", "BLOCKED_APP", "Slack", old_z),
            ("evt-boundary", "sess-1", "PASS_STARTED", "mail.google.com", exact_cutoff.isoformat()),
            ("evt-recent", "sess-1", "PASS_EXPIRED", "mail.google.com", recent.isoformat()),
        ]
        conn.executemany(
            """
            INSERT INTO session_events (
                event_id, session_id, event_type, target_label, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            events,
        )

    deleted = db.purge_old_events(retention_days=30, now=now)
    assert deleted == 2

    with db.read_connection() as conn:
        remaining = {
            row["event_id"]
            for row in conn.execute("SELECT event_id FROM session_events").fetchall()
        }
    assert remaining == {"evt-boundary", "evt-recent"}

    with pytest.raises(ValidationError):
        db.purge_old_events(retention_days=-1, now=now)
    with pytest.raises(ValidationError):
        db.purge_old_events(retention_days=True, now=now)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        db.purge_old_events(retention_days=30, now=datetime(2026, 12, 27, 10, 0))
