"""Unit tests for SessionController core session lifecycle (M1.4)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lockin.controller import AllowlistRuleInput, SessionController
from lockin.models import (
    ConflictError,
    EventType,
    NotFoundError,
    RuleTargetType,
    SessionStatus,
    ValidationError,
)
from lockin.storage import Database


class _FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


def _utc(hour: int = 10, minute: int = 0) -> datetime:
    return datetime(2026, 12, 28, hour, minute, tzinfo=timezone.utc)


def _default_rules() -> list[AllowlistRuleInput]:
    return [
        AllowlistRuleInput(
            target_type=RuleTargetType.APP,
            target_value="  com.microsoft.VSCode  ",
            display_name="  VS Code  ",
        ),
        AllowlistRuleInput(
            target_type=RuleTargetType.DOMAIN,
            target_value="leetcode.com",
            display_name="LeetCode",
        ),
    ]


def _new_controller(tmp_path: Path) -> tuple[Database, SessionController, _FakeClock]:
    db = Database(tmp_path / "LockIn" / "focus.db")
    db.initialize()
    clock = _FakeClock(_utc(10, 0))
    return db, SessionController(db, clock=clock), clock


def test_start_session_persists_session_and_rules(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    assert controller.get_active_session() is None

    session, rules = controller.start_session(3600, _default_rules())

    assert session.status == SessionStatus.ACTIVE
    assert session.duration_sec == 3600
    assert session.started_at == clock.current
    assert session.ends_at == clock.current + timedelta(seconds=3600)
    assert session.max_passes == 2
    assert session.passes_used == 0
    assert session.override_reason is None

    assert len(rules) == 2
    assert rules[0].target_value == "com.microsoft.VSCode"
    assert rules[0].display_name == "VS Code"
    assert all(rule.session_id == session.session_id for rule in rules)

    assert controller.get_active_session() == session
    assert controller.get_session(session.session_id) == session
    assert controller.get_session_rules(session.session_id) == rules


def test_start_session_validation_failures_leave_db_empty(tmp_path: Path) -> None:
    db, controller, _ = _new_controller(tmp_path)

    with pytest.raises(ValidationError):
        controller.start_session(3600, [])

    for bad_duration in (0, -60, True):
        with pytest.raises(ValidationError):
            controller.start_session(bad_duration, _default_rules())

    duplicate_rules = [
        AllowlistRuleInput(RuleTargetType.DOMAIN, "leetcode.com", "LeetCode"),
        AllowlistRuleInput(RuleTargetType.DOMAIN, "  leetcode.com  ", "LeetCode Copy"),
    ]
    with pytest.raises(ValidationError):
        controller.start_session(3600, duplicate_rules)

    blank_display = [
        AllowlistRuleInput(RuleTargetType.APP, "com.microsoft.VSCode", "   "),
    ]
    with pytest.raises(ValidationError):
        controller.start_session(3600, blank_display)

    with db.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM focus_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM allowlist_rules").fetchone()[0] == 0


def test_start_session_rejects_second_active_session(tmp_path: Path) -> None:
    _, controller, _ = _new_controller(tmp_path)
    controller.start_session(3600, _default_rules())

    with pytest.raises(ConflictError):
        controller.start_session(1800, _default_rules())


def test_end_session_completed_and_allows_new_session(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    first, _ = controller.start_session(3600, _default_rules())

    ended = controller.end_session(first.session_id, SessionStatus.COMPLETED)
    assert ended.status == SessionStatus.COMPLETED
    assert ended.override_reason is None
    assert controller.get_active_session() is None
    assert controller.list_session_events(first.session_id) == []

    clock.advance(120)
    second, _ = controller.start_session(1800, _default_rules())
    assert controller.get_active_session() == second


def test_end_session_overridden_logs_event_atomically(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())

    clock.advance(300)
    ended = controller.end_session(
        session.session_id,
        status=SessionStatus.OVERRIDDEN,
        override_reason="  Urgent production incident  ",
    )
    assert ended.status == SessionStatus.OVERRIDDEN
    assert ended.override_reason == "Urgent production incident"
    assert controller.get_active_session() is None

    events = controller.list_session_events(session.session_id)
    assert len(events) == 1
    assert events[0].event_type == EventType.OVERRIDE_USED
    assert events[0].target_label == "session_override"
    assert events[0].created_at == clock.current


def test_end_session_invalid_inputs_and_conflicts(tmp_path: Path) -> None:
    _, controller, _ = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())

    for bad_reason in (None, "", "   "):
        with pytest.raises(ValidationError):
            controller.end_session(
                session.session_id,
                status=SessionStatus.OVERRIDDEN,
                override_reason=bad_reason,
            )

    with pytest.raises(ValidationError):
        controller.end_session(session.session_id, status=SessionStatus.ACTIVE)

    assert controller.get_session(session.session_id).status == SessionStatus.ACTIVE

    controller.end_session(session.session_id, status=SessionStatus.COMPLETED)
    with pytest.raises(ConflictError):
        controller.end_session(session.session_id, status=SessionStatus.COMPLETED)
    with pytest.raises(ConflictError):
        controller.end_session(
            session.session_id,
            status=SessionStatus.OVERRIDDEN,
            override_reason="Too late",
        )


def test_delete_session_blocks_active_and_cascades_completed(tmp_path: Path) -> None:
    db, controller, _ = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())
    controller.log_event(session.session_id, EventType.BLOCKED_TAB, "youtube.com")

    with pytest.raises(ConflictError):
        controller.delete_session(session.session_id)
    assert controller.get_active_session() is not None

    controller.end_session(session.session_id, SessionStatus.COMPLETED)
    controller.delete_session(session.session_id)

    with db.read_connection() as conn:
        for table in ("focus_sessions", "allowlist_rules", "session_events"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_log_and_list_session_events_chronological(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())

    first = controller.log_event(session.session_id, EventType.BLOCKED_APP, "  Slack  ")
    clock.advance(15)
    second = controller.log_event(session.session_id, EventType.BLOCKED_TAB, "youtube.com")

    assert first.target_label == "Slack"
    events = controller.list_session_events(session.session_id)
    assert events == [first, second]
    assert events[0].created_at < events[1].created_at

    with pytest.raises(ValidationError):
        controller.log_event(session.session_id, EventType.BLOCKED_TAB, "   ")


def test_unknown_session_id_raises_not_found(tmp_path: Path) -> None:
    _, controller, _ = _new_controller(tmp_path)
    missing = "non-existent-session"

    with pytest.raises(NotFoundError):
        controller.get_session(missing)
    with pytest.raises(NotFoundError):
        controller.get_session_rules(missing)
    with pytest.raises(NotFoundError):
        controller.end_session(missing, SessionStatus.COMPLETED)
    with pytest.raises(NotFoundError):
        controller.delete_session(missing)
    with pytest.raises(NotFoundError):
        controller.log_event(missing, EventType.BLOCKED_TAB, "youtube.com")
    with pytest.raises(NotFoundError):
        controller.list_session_events(missing)
