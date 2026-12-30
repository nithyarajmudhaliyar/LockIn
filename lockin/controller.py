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
    EmergencyPass,
    EventType,
    FocusSession,
    MAX_EMERGENCY_PASSES,
    NotFoundError,
    PASS_DURATION_SEC,
    PassStatus,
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
_PASS_COLUMNS = (
    "pass_id, session_id, request_id, target_domain, target_bundle_id, "
    "started_at, expires_at, status, override_reason"
)
_EVENT_COLUMNS = "event_id, session_id, event_type, target_label, created_at"


@dataclass(frozen=True)
class AllowlistRuleInput:
    """Caller-provided allowlist entry before UUID assignment."""

    target_type: RuleTargetType
    target_value: str
    display_name: str


@dataclass(frozen=True)
class PassActivationResult:
    """Result of activating or idempotently replaying an emergency pass."""

    emergency_pass: EmergencyPass
    passes_remaining: int


def _require_positive_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer.")
    if value <= 0:
        raise ValidationError(f"{field_name} must be greater than 0.")
    return value


def _normalize_request_id(value: object) -> str:
    if not isinstance(value, str):
        raise ValidationError("request_id must be a non-empty string.")
    stripped = value.strip()
    if not stripped:
        raise ValidationError("request_id must not be empty.")
    return stripped


def _normalize_pass_targets(
    target_domain: str | None,
    target_bundle_id: str | None,
) -> tuple[str | None, str | None]:
    if target_domain is not None and not isinstance(target_domain, str):
        raise ValidationError("target_domain must be a string or None.")
    if target_bundle_id is not None and not isinstance(target_bundle_id, str):
        raise ValidationError("target_bundle_id must be a string or None.")

    clean_domain = (
        target_domain.strip().lower() or None if target_domain is not None else None
    )
    clean_bundle_id = (
        target_bundle_id.strip() or None if target_bundle_id is not None else None
    )
    if clean_domain is None and clean_bundle_id is None:
        raise ValidationError(
            "At least one of target_domain or target_bundle_id is required."
        )
    return clean_domain, clean_bundle_id


def _pass_target_label(
    target_domain: str | None,
    target_bundle_id: str | None,
) -> str:
    if target_domain is not None:
        return target_domain
    assert target_bundle_id is not None
    return target_bundle_id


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


def _row_to_pass(row: sqlite3.Row) -> EmergencyPass:
    return EmergencyPass(
        pass_id=row["pass_id"],
        session_id=row["session_id"],
        request_id=row["request_id"],
        started_at=_parse_utc(row["started_at"]),
        expires_at=_parse_utc(row["expires_at"]),
        status=PassStatus(row["status"]),
        target_domain=row["target_domain"],
        target_bundle_id=row["target_bundle_id"],
        override_reason=row["override_reason"],
    )


def _row_to_event(row: sqlite3.Row) -> SessionEvent:
    return SessionEvent(
        event_id=row["event_id"],
        session_id=row["session_id"],
        event_type=EventType(row["event_type"]),
        target_label=row["target_label"],
        created_at=_parse_utc(row["created_at"]),
    )


def _insert_event(conn: sqlite3.Connection, event: SessionEvent) -> None:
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


def _require_session_row(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = conn.execute(
        f"SELECT {_SESSION_COLUMNS} FROM focus_sessions WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Session not found: {session_id}")
    return row


def _require_pass_row(conn: sqlite3.Connection, pass_id: str) -> sqlite3.Row:
    row = conn.execute(
        f"SELECT {_PASS_COLUMNS} FROM emergency_passes WHERE pass_id = ?",
        (pass_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Emergency pass not found: {pass_id}")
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
        _require_positive_int(duration_sec, "duration_sec")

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
            ended_at = self._clock()
            active_passes = conn.execute(
                f"""
                SELECT {_PASS_COLUMNS}
                FROM emergency_passes
                WHERE session_id = ? AND status IN ('ACTIVE', 'EXTENDED')
                ORDER BY started_at ASC, rowid ASC
                """,
                (updated.session_id,),
            ).fetchall()
            for pass_row in active_passes:
                conn.execute(
                    "UPDATE emergency_passes SET status = ? WHERE pass_id = ?",
                    (PassStatus.EXPIRED.value, pass_row["pass_id"]),
                )
                expired_event = SessionEvent(
                    event_id=str(uuid.uuid4()),
                    session_id=updated.session_id,
                    event_type=EventType.PASS_EXPIRED,
                    target_label=_pass_target_label(
                        pass_row["target_domain"],
                        pass_row["target_bundle_id"],
                    ),
                    created_at=ended_at,
                )
                _insert_event(conn, expired_event)

            if updated.status == SessionStatus.OVERRIDDEN:
                event = SessionEvent(
                    event_id=str(uuid.uuid4()),
                    session_id=updated.session_id,
                    event_type=EventType.OVERRIDE_USED,
                    target_label="session_override",
                    created_at=ended_at,
                )
                _insert_event(conn, event)

        return updated

    def activate_emergency_pass(
        self,
        session_id: str,
        request_id: str,
        target_domain: str | None = None,
        target_bundle_id: str | None = None,
        duration_sec: int = PASS_DURATION_SEC,
    ) -> PassActivationResult:
        """Atomically activate a non-chaining emergency pass with request_id idempotency."""
        clean_request_id = _normalize_request_id(request_id)
        clean_duration = _require_positive_int(duration_sec, "duration_sec")
        clean_domain, clean_bundle_id = _normalize_pass_targets(
            target_domain, target_bundle_id
        )

        with self.db.write_transaction() as conn:
            session = _row_to_session(_require_session_row(conn, session_id))

            existing_row = conn.execute(
                f"""
                SELECT {_PASS_COLUMNS}
                FROM emergency_passes
                WHERE session_id = ? AND request_id = ?
                """,
                (session.session_id, clean_request_id),
            ).fetchone()
            if existing_row is not None:
                existing_pass = _row_to_pass(existing_row)
                if (
                    existing_pass.target_domain != clean_domain
                    or existing_pass.target_bundle_id != clean_bundle_id
                ):
                    raise ConflictError(
                        f"request_id {clean_request_id!r} was already used for a different target."
                    )
                return PassActivationResult(
                    emergency_pass=existing_pass,
                    passes_remaining=session.max_passes - session.passes_used,
                )

            if session.status != SessionStatus.ACTIVE:
                raise ConflictError(
                    f"Cannot activate pass for session in status {session.status}."
                )

            active_row = conn.execute(
                """
                SELECT pass_id
                FROM emergency_passes
                WHERE session_id = ? AND status IN ('ACTIVE', 'EXTENDED')
                LIMIT 1
                """,
                (session.session_id,),
            ).fetchone()
            if active_row is not None:
                raise ConflictError(
                    f"Another emergency pass is already active: {active_row['pass_id']}"
                )

            if session.passes_used >= session.max_passes:
                raise ConflictError("No emergency passes remaining for this session.")

            started_at = self._clock()
            new_pass = EmergencyPass(
                pass_id=str(uuid.uuid4()),
                session_id=session.session_id,
                request_id=clean_request_id,
                started_at=started_at,
                expires_at=started_at + timedelta(seconds=clean_duration),
                status=PassStatus.ACTIVE,
                target_domain=clean_domain,
                target_bundle_id=clean_bundle_id,
                override_reason=None,
            )
            conn.execute(
                """
                INSERT INTO emergency_passes (
                    pass_id, session_id, request_id, target_domain, target_bundle_id,
                    started_at, expires_at, status, override_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_pass.pass_id,
                    new_pass.session_id,
                    new_pass.request_id,
                    new_pass.target_domain,
                    new_pass.target_bundle_id,
                    _format_utc(new_pass.started_at),
                    _format_utc(new_pass.expires_at),
                    new_pass.status.value,
                    new_pass.override_reason,
                ),
            )
            conn.execute(
                """
                UPDATE focus_sessions
                SET passes_used = passes_used + 1
                WHERE session_id = ?
                """,
                (session.session_id,),
            )
            _insert_event(
                conn,
                SessionEvent(
                    event_id=str(uuid.uuid4()),
                    session_id=session.session_id,
                    event_type=EventType.PASS_STARTED,
                    target_label=_pass_target_label(
                        new_pass.target_domain, new_pass.target_bundle_id
                    ),
                    created_at=started_at,
                ),
            )
            return PassActivationResult(
                emergency_pass=new_pass,
                passes_remaining=session.max_passes - (session.passes_used + 1),
            )

    def get_active_pass(self, session_id: str) -> EmergencyPass | None:
        """Return the ACTIVE or EXTENDED pass for a session, or None."""
        with self.db.read_connection() as conn:
            _require_session_row(conn, session_id)
            row = conn.execute(
                f"""
                SELECT {_PASS_COLUMNS}
                FROM emergency_passes
                WHERE session_id = ? AND status IN ('ACTIVE', 'EXTENDED')
                ORDER BY started_at DESC, rowid DESC
                LIMIT 1
                """,
                (session_id,),
            ).fetchone()
        return _row_to_pass(row) if row is not None else None

    def list_session_passes(self, session_id: str) -> list[EmergencyPass]:
        """Return all emergency passes for a session ordered chronologically."""
        with self.db.read_connection() as conn:
            _require_session_row(conn, session_id)
            rows = conn.execute(
                f"""
                SELECT {_PASS_COLUMNS}
                FROM emergency_passes
                WHERE session_id = ?
                ORDER BY started_at ASC, rowid ASC
                """,
                (session_id,),
            ).fetchall()
        return [_row_to_pass(row) for row in rows]

    def expire_emergency_pass(self, pass_id: str) -> EmergencyPass:
        """Atomically expire a pass and log a PASS_EXPIRED event."""
        with self.db.write_transaction() as conn:
            current = _row_to_pass(_require_pass_row(conn, pass_id))
            if current.status == PassStatus.EXPIRED:
                raise ConflictError(f"Emergency pass {pass_id} is already expired.")

            updated = EmergencyPass(
                pass_id=current.pass_id,
                session_id=current.session_id,
                request_id=current.request_id,
                started_at=current.started_at,
                expires_at=current.expires_at,
                status=PassStatus.EXPIRED,
                target_domain=current.target_domain,
                target_bundle_id=current.target_bundle_id,
                override_reason=current.override_reason,
            )
            conn.execute(
                "UPDATE emergency_passes SET status = ? WHERE pass_id = ?",
                (updated.status.value, updated.pass_id),
            )
            _insert_event(
                conn,
                SessionEvent(
                    event_id=str(uuid.uuid4()),
                    session_id=updated.session_id,
                    event_type=EventType.PASS_EXPIRED,
                    target_label=_pass_target_label(
                        updated.target_domain, updated.target_bundle_id
                    ),
                    created_at=self._clock(),
                ),
            )
            return updated

    def extend_emergency_pass(
        self,
        pass_id: str,
        extra_sec: int = PASS_DURATION_SEC,
        override_reason: str | None = None,
    ) -> EmergencyPass:
        """Extend an active/extended pass within an ACTIVE session atomically."""
        clean_extra = _require_positive_int(extra_sec, "extra_sec")
        if override_reason is not None and not isinstance(override_reason, str):
            raise ValidationError("override_reason must be a string or None.")
        cleaned_reason = (
            override_reason.strip() or None if override_reason is not None else None
        )

        with self.db.write_transaction() as conn:
            current = _row_to_pass(_require_pass_row(conn, pass_id))
            session = _row_to_session(_require_session_row(conn, current.session_id))
            if session.status != SessionStatus.ACTIVE:
                raise ConflictError(
                    f"Cannot extend pass while session is {session.status}."
                )
            if current.status == PassStatus.EXPIRED:
                raise ConflictError(f"Emergency pass {pass_id} is already expired.")

            stored_reason = (
                cleaned_reason if cleaned_reason is not None else current.override_reason
            )
            updated = EmergencyPass(
                pass_id=current.pass_id,
                session_id=current.session_id,
                request_id=current.request_id,
                started_at=current.started_at,
                expires_at=current.expires_at + timedelta(seconds=clean_extra),
                status=PassStatus.EXTENDED,
                target_domain=current.target_domain,
                target_bundle_id=current.target_bundle_id,
                override_reason=stored_reason,
            )
            conn.execute(
                """
                UPDATE emergency_passes
                SET expires_at = ?, status = ?, override_reason = ?
                WHERE pass_id = ?
                """,
                (
                    _format_utc(updated.expires_at),
                    updated.status.value,
                    updated.override_reason,
                    updated.pass_id,
                ),
            )
            if cleaned_reason is not None:
                _insert_event(
                    conn,
                    SessionEvent(
                        event_id=str(uuid.uuid4()),
                        session_id=updated.session_id,
                        event_type=EventType.OVERRIDE_USED,
                        target_label=_pass_target_label(
                            updated.target_domain, updated.target_bundle_id
                        ),
                        created_at=self._clock(),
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
            _insert_event(conn, event)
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
