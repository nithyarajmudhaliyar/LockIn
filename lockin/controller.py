"""Core focus session lifecycle controller for LockIn."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

from lockin.models import (
    AllowlistRule,
    ConflictError,
    EventType,
    FocusSession,
    MAX_EMERGENCY_PASSES,
    NotFoundError,
    RuleTargetType,
    SessionEvent,
    SessionStatus,
    ValidationError,
)
from lockin.storage import Database

_SESSION_COLUMNS = (
    "session_id, status, duration_sec, started_at, ends_at, "
    "max_passes, passes_used, override_reason"
)
_RULE_COLUMNS = "rule_id, session_id, target_type, target_value, display_name"
_EVENT_COLUMNS = "event_id, session_id, event_type, target_label, created_at"


@dataclass(frozen=True)
class AllowlistRuleInput:
    """Caller-provided allowlist entry before UUID assignment."""

    target_type: RuleTargetType
    target_value: str
    display_name: str


def _format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError(f"Stored timestamp must be timezone-aware: {value!r}")
    return parsed.astimezone(timezone.utc)


def _row_to_session(row: sqlite3.Row) -> FocusSession:
    return FocusSession(
        session_id=row["session_id"],
        status=SessionStatus(row["status"]),
        duration_sec=row["duration_sec"],
        started_at=_parse_utc(row["started_at"]),
        ends_at=_parse_utc(row["ends_at"]),
        max_passes=row["max_passes"],
        passes_used=row["passes_used"],
        override_reason=row["override_reason"],
    )


def _row_to_rule(row: sqlite3.Row) -> AllowlistRule:
    return AllowlistRule(
        rule_id=row["rule_id"],
        session_id=row["session_id"],
        target_type=RuleTargetType(row["target_type"]),
        target_value=row["target_value"],
        display_name=row["display_name"],
    )


def _row_to_event(row: sqlite3.Row) -> SessionEvent:
    return SessionEvent(
        event_id=row["event_id"],
        session_id=row["session_id"],
        event_type=EventType(row["event_type"]),
        target_label=row["target_label"],
        created_at=_parse_utc(row["created_at"]),
    )


def _require_session_row(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = conn.execute(
        f"SELECT {_SESSION_COLUMNS} FROM focus_sessions WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Session not found: {session_id}")
    return row


class SessionController:
    """Coordinates validated, atomic focus session lifecycle operations."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db
        self._clock = (
            clock if clock is not None else (lambda: datetime.now(timezone.utc))
        )

    def start_session(
        self,
        duration_sec: int,
        rules: Sequence[AllowlistRuleInput],
        max_passes: int = MAX_EMERGENCY_PASSES,
    ) -> tuple[FocusSession, list[AllowlistRule]]:
        """Create and lock a new ACTIVE session with its allowlist rules atomically."""
        if isinstance(duration_sec, bool) or not isinstance(duration_sec, int):
            raise ValidationError("duration_sec must be an integer.")
        if duration_sec <= 0:
            raise ValidationError("duration_sec must be greater than 0.")

        rule_inputs = list(rules)
        if not rule_inputs:
            raise ValidationError("At least one allowlist rule is required.")

        session_id = str(uuid.uuid4())
        started_at = self._clock()
        ends_at = started_at + timedelta(seconds=duration_sec)
        session = FocusSession(
            session_id=session_id,
            status=SessionStatus.ACTIVE,
            duration_sec=duration_sec,
            started_at=started_at,
            ends_at=ends_at,
            max_passes=max_passes,
            passes_used=0,
            override_reason=None,
        )

        validated_rules: list[AllowlistRule] = []
        seen_keys: set[tuple[RuleTargetType, str]] = set()
        for entry in rule_inputs:
            if not isinstance(entry, AllowlistRuleInput):
                raise ValidationError("Each rule must be an AllowlistRuleInput.")
            rule = AllowlistRule(
                rule_id=str(uuid.uuid4()),
                session_id=session_id,
                target_type=entry.target_type,
                target_value=entry.target_value,
                display_name=entry.display_name,
            )
            key = (rule.target_type, rule.target_value)
            if key in seen_keys:
                raise ValidationError(
                    f"Duplicate allowlist rule: ({rule.target_type}, {rule.target_value})"
                )
            seen_keys.add(key)
            validated_rules.append(rule)

        with self.db.write_transaction() as conn:
            existing = conn.execute(
                "SELECT session_id FROM focus_sessions WHERE status = ? LIMIT 1",
                (SessionStatus.ACTIVE.value,),
            ).fetchone()
            if existing is not None:
                raise ConflictError(
                    f"An active focus session already exists: {existing['session_id']}"
                )

            conn.execute(
                """
                INSERT INTO focus_sessions (
                    session_id, status, duration_sec, started_at, ends_at,
                    max_passes, passes_used, override_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.session_id,
                    session.status.value,
                    session.duration_sec,
                    _format_utc(session.started_at),
                    _format_utc(session.ends_at),
                    session.max_passes,
                    session.passes_used,
                    session.override_reason,
                ),
            )
            conn.executemany(
                """
                INSERT INTO allowlist_rules (
                    rule_id, session_id, target_type, target_value, display_name
                ) VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        rule.rule_id,
                        rule.session_id,
                        rule.target_type.value,
                        rule.target_value,
                        rule.display_name,
                    )
                    for rule in validated_rules
                ],
            )

        return session, validated_rules

    def get_active_session(self) -> FocusSession | None:
        """Return the currently ACTIVE focus session, or None."""
        with self.db.read_connection() as conn:
            row = conn.execute(
                f"""
                SELECT {_SESSION_COLUMNS}
                FROM focus_sessions
                WHERE status = ?
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (SessionStatus.ACTIVE.value,),
            ).fetchone()
        return _row_to_session(row) if row is not None else None

    def get_session(self, session_id: str) -> FocusSession:
        """Return a session by ID or raise NotFoundError."""
        with self.db.read_connection() as conn:
            return _row_to_session(_require_session_row(conn, session_id))

    def get_session_rules(self, session_id: str) -> list[AllowlistRule]:
        """Return allowlist rules for a session or raise NotFoundError if missing."""
        with self.db.read_connection() as conn:
            _require_session_row(conn, session_id)
            rows = conn.execute(
                f"""
                SELECT {_RULE_COLUMNS}
                FROM allowlist_rules
                WHERE session_id = ?
                ORDER BY rowid ASC
                """,
                (session_id,),
            ).fetchall()
        return [_row_to_rule(row) for row in rows]

    def end_session(
        self,
        session_id: str,
        status: SessionStatus = SessionStatus.COMPLETED,
        override_reason: str | None = None,
    ) -> FocusSession:
        """Transition an ACTIVE session to COMPLETED or OVERRIDDEN atomically."""
        if not isinstance(status, SessionStatus):
            raise ValidationError("status must be a valid SessionStatus.")
        if status == SessionStatus.ACTIVE:
            raise ValidationError("Cannot end a session with status ACTIVE.")
        if override_reason is not None and not isinstance(override_reason, str):
            raise ValidationError("override_reason must be a string or None.")
        cleaned_reason = (
            override_reason.strip() or None if override_reason is not None else None
        )
        if status == SessionStatus.OVERRIDDEN and cleaned_reason is None:
            raise ValidationError(
                "override_reason must be non-empty when status is OVERRIDDEN."
            )

        with self.db.write_transaction() as conn:
            current = _row_to_session(_require_session_row(conn, session_id))
            if current.status != SessionStatus.ACTIVE:
                raise ConflictError(
                    f"Session {session_id} cannot be ended from status {current.status}."
                )

            updated = FocusSession(
                session_id=current.session_id,
                status=status,
                duration_sec=current.duration_sec,
                started_at=current.started_at,
                ends_at=current.ends_at,
                max_passes=current.max_passes,
                passes_used=current.passes_used,
                override_reason=cleaned_reason,
            )
            conn.execute(
                """
                UPDATE focus_sessions
                SET status = ?, override_reason = ?
                WHERE session_id = ?
                """,
                (updated.status.value, updated.override_reason, updated.session_id),
            )
            if updated.status == SessionStatus.OVERRIDDEN:
                event = SessionEvent(
                    event_id=str(uuid.uuid4()),
                    session_id=updated.session_id,
                    event_type=EventType.OVERRIDE_USED,
                    target_label="session_override",
                    created_at=self._clock(),
                )
                conn.execute(
                    """
                    INSERT INTO session_events (
                        event_id, session_id, event_type, target_label, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        event.event_id,
                        event.session_id,
                        event.event_type.value,
                        event.target_label,
                        _format_utc(event.created_at),
                    ),
                )

        return updated

    def delete_session(self, session_id: str) -> None:
        """Delete a non-ACTIVE session and cascade-delete its child records."""
        with self.db.write_transaction() as conn:
            row = _require_session_row(conn, session_id)
            if row["status"] == SessionStatus.ACTIVE.value:
                raise ConflictError(
                    f"Cannot delete ACTIVE session {session_id}; end it first."
                )
            conn.execute(
                "DELETE FROM focus_sessions WHERE session_id = ?",
                (session_id,),
            )

    def log_event(
        self,
        session_id: str,
        event_type: EventType,
        target_label: str,
    ) -> SessionEvent:
        """Record a privacy-safe local audit event for an existing session."""
        event = SessionEvent(
            event_id=str(uuid.uuid4()),
            session_id=session_id,
            event_type=event_type,
            target_label=target_label,
            created_at=self._clock(),
        )
        with self.db.write_transaction() as conn:
            _require_session_row(conn, event.session_id)
            conn.execute(
                """
                INSERT INTO session_events (
                    event_id, session_id, event_type, target_label, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.session_id,
                    event.event_type.value,
                    event.target_label,
                    _format_utc(event.created_at),
                ),
            )
        return event

    def list_session_events(self, session_id: str) -> list[SessionEvent]:
        """Return session events ordered chronologically (created_at ASC)."""
        with self.db.read_connection() as conn:
            _require_session_row(conn, session_id)
            rows = conn.execute(
                f"""
                SELECT {_EVENT_COLUMNS}
                FROM session_events
                WHERE session_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (session_id,),
            ).fetchall()
        return [_row_to_event(row) for row in rows]
