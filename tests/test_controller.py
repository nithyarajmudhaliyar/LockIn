"""Unit tests for SessionController core session lifecycle (M1.4)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading

import pytest

from lockin.controller import AllowlistRuleInput, SessionController
from lockin.models import (
    ConflictError,
    EventType,
    NotFoundError,
    PASS_DURATION_SEC,
    PassStatus,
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
    with pytest.raises(NotFoundError):
        controller.activate_emergency_pass(
            missing, request_id="req-1", target_domain="mail.google.com"
        )
    with pytest.raises(NotFoundError):
        controller.get_active_pass(missing)
    with pytest.raises(NotFoundError):
        controller.list_session_passes(missing)


def test_activate_emergency_pass_target_variants(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules(), max_passes=3)

    res1 = controller.activate_emergency_pass(
        session.session_id,
        request_id="  req-1  ",
        target_domain="  Mail.Google.COM  ",
    )
    assert res1.emergency_pass.request_id == "req-1"
    assert res1.emergency_pass.target_domain == "mail.google.com"
    assert res1.emergency_pass.target_bundle_id is None
    assert res1.emergency_pass.status == PassStatus.ACTIVE
    assert res1.emergency_pass.expires_at == clock.current + timedelta(
        seconds=PASS_DURATION_SEC
    )
    assert res1.passes_remaining == 2
    assert controller.get_session(session.session_id).passes_used == 1
    assert controller.get_active_pass(session.session_id) == res1.emergency_pass

    clock.advance(60)
    controller.expire_emergency_pass(res1.emergency_pass.pass_id)

    clock.advance(60)
    res2 = controller.activate_emergency_pass(
        session.session_id,
        request_id="req-2",
        target_bundle_id="  com.google.Chrome.app.Gmail  ",
        duration_sec=180,
    )
    assert res2.emergency_pass.target_domain is None
    assert res2.emergency_pass.target_bundle_id == "com.google.Chrome.app.Gmail"
    assert res2.emergency_pass.expires_at == clock.current + timedelta(seconds=180)
    assert res2.passes_remaining == 1

    clock.advance(60)
    controller.expire_emergency_pass(res2.emergency_pass.pass_id)

    clock.advance(60)
    res3 = controller.activate_emergency_pass(
        session.session_id,
        request_id="req-3",
        target_domain="SLACK.COM",
        target_bundle_id="com.tinyspeck.slackmacgap",
    )
    assert res3.emergency_pass.target_domain == "slack.com"
    assert res3.emergency_pass.target_bundle_id == "com.tinyspeck.slackmacgap"
    assert res3.passes_remaining == 0

    passes = controller.list_session_passes(session.session_id)
    assert [p.request_id for p in passes] == ["req-1", "req-2", "req-3"]

    started_events = [
        e
        for e in controller.list_session_events(session.session_id)
        if e.event_type == EventType.PASS_STARTED
    ]
    assert [e.target_label for e in started_events] == [
        "mail.google.com",
        "com.google.Chrome.app.Gmail",
        "slack.com",
    ]


def test_activate_emergency_pass_validation_failures(tmp_path: Path) -> None:
    _, controller, _ = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())

    for bad_request_id in ("", "   "):
        with pytest.raises(ValidationError):
            controller.activate_emergency_pass(
                session.session_id,
                request_id=bad_request_id,
                target_domain="mail.google.com",
            )

    with pytest.raises(ValidationError):
        controller.activate_emergency_pass(session.session_id, request_id="req-1")
    with pytest.raises(ValidationError):
        controller.activate_emergency_pass(
            session.session_id,
            request_id="req-1",
            target_domain="   ",
            target_bundle_id="   ",
        )

    for bad_duration in (0, -30, True):
        with pytest.raises(ValidationError):
            controller.activate_emergency_pass(
                session.session_id,
                request_id="req-1",
                target_domain="mail.google.com",
                duration_sec=bad_duration,
            )

    assert controller.get_session(session.session_id).passes_used == 0
    assert controller.list_session_passes(session.session_id) == []


def test_emergency_pass_cap_and_no_chaining(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules(), max_passes=2)

    p1 = controller.activate_emergency_pass(
        session.session_id, request_id="req-1", target_domain="mail.google.com"
    ).emergency_pass

    # Cannot chain while first pass is ACTIVE.
    with pytest.raises(ConflictError):
        controller.activate_emergency_pass(
            session.session_id, request_id="req-chain-1", target_domain="calendar.google.com"
        )

    # Cannot chain while first pass is EXTENDED either.
    clock.advance(60)
    controller.extend_emergency_pass(p1.pass_id, extra_sec=120)
    with pytest.raises(ConflictError):
        controller.activate_emergency_pass(
            session.session_id, request_id="req-chain-2", target_domain="calendar.google.com"
        )

    controller.expire_emergency_pass(p1.pass_id)

    clock.advance(60)
    p2 = controller.activate_emergency_pass(
        session.session_id, request_id="req-2", target_domain="mail.google.com"
    ).emergency_pass
    controller.expire_emergency_pass(p2.pass_id)

    with pytest.raises(ConflictError):
        controller.activate_emergency_pass(
            session.session_id, request_id="req-3", target_domain="mail.google.com"
        )
    assert controller.get_session(session.session_id).passes_used == 2
    assert controller.get_active_pass(session.session_id) is None


def test_emergency_pass_idempotent_retry_and_target_mismatch(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules(), max_passes=1)

    first = controller.activate_emergency_pass(
        session.session_id, request_id="req-idem", target_domain="mail.google.com"
    )
    assert first.passes_remaining == 0

    # Retrying with the same request_id (even at cap, with different casing/spacing) returns original pass.
    clock.advance(10)
    replay = controller.activate_emergency_pass(
        session.session_id,
        request_id="  req-idem  ",
        target_domain="  MAIL.GOOGLE.COM  ",
    )
    assert replay.emergency_pass == first.emergency_pass
    assert replay.passes_remaining == 0
    assert controller.get_session(session.session_id).passes_used == 1
    assert len(controller.list_session_passes(session.session_id)) == 1
    assert [
        e
        for e in controller.list_session_events(session.session_id)
        if e.event_type == EventType.PASS_STARTED
    ] == [controller.list_session_events(session.session_id)[0]]

    # Reusing request_id for a different target fails with ConflictError.
    with pytest.raises(ConflictError):
        controller.activate_emergency_pass(
            session.session_id,
            request_id="req-idem",
            target_domain="calendar.google.com",
        )


def test_expire_and_extend_emergency_pass_rules(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())

    with pytest.raises(NotFoundError):
        controller.expire_emergency_pass("missing-pass")
    with pytest.raises(NotFoundError):
        controller.extend_emergency_pass("missing-pass")

    active_pass = controller.activate_emergency_pass(
        session.session_id, request_id="req-1", target_domain="github.com"
    ).emergency_pass

    with pytest.raises(ValidationError):
        controller.extend_emergency_pass(active_pass.pass_id, extra_sec=0)
    with pytest.raises(ValidationError):
        controller.extend_emergency_pass(active_pass.pass_id, extra_sec=True)

    clock.advance(30)
    extended = controller.extend_emergency_pass(
        active_pass.pass_id,
        extra_sec=180,
        override_reason="  PR review required  ",
    )
    assert extended.status == PassStatus.EXTENDED
    assert extended.expires_at == active_pass.expires_at + timedelta(seconds=180)
    assert extended.override_reason == "PR review required"

    events = controller.list_session_events(session.session_id)
    assert events[-1].event_type == EventType.OVERRIDE_USED
    assert events[-1].target_label == "github.com"

    # Subsequent extension without override_reason preserves the stored reason and logs no extra override event.
    event_count_before = len(events)
    extended_again = controller.extend_emergency_pass(active_pass.pass_id, extra_sec=60)
    assert extended_again.override_reason == "PR review required"
    assert len(controller.list_session_events(session.session_id)) == event_count_before

    clock.advance(60)
    expired = controller.expire_emergency_pass(active_pass.pass_id)
    assert expired.status == PassStatus.EXPIRED
    assert controller.get_active_pass(session.session_id) is None
    assert controller.list_session_events(session.session_id)[-1].event_type == (
        EventType.PASS_EXPIRED
    )

    with pytest.raises(ConflictError):
        controller.expire_emergency_pass(active_pass.pass_id)
    with pytest.raises(ConflictError):
        controller.extend_emergency_pass(active_pass.pass_id, extra_sec=60)

    # Ending the session rejects future pass activation.
    controller.end_session(session.session_id, SessionStatus.COMPLETED)
    with pytest.raises(ConflictError):
        controller.activate_emergency_pass(
            session.session_id, request_id="req-after-end", target_domain="mail.google.com"
        )


def test_end_session_expires_active_pass_atomically(tmp_path: Path) -> None:
    _, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules())
    active_pass = controller.activate_emergency_pass(
        session.session_id, request_id="req-1", target_domain="mail.google.com"
    ).emergency_pass

    clock.advance(45)
    ended = controller.end_session(session.session_id, SessionStatus.COMPLETED)
    assert ended.status == SessionStatus.COMPLETED
    assert controller.get_active_pass(session.session_id) is None

    persisted_pass = controller.list_session_passes(session.session_id)[0]
    assert persisted_pass.pass_id == active_pass.pass_id
    assert persisted_pass.status == PassStatus.EXPIRED
    assert [e.event_type for e in controller.list_session_events(session.session_id)] == [
        EventType.PASS_STARTED,
        EventType.PASS_EXPIRED,
    ]

    with pytest.raises(ConflictError):
        controller.extend_emergency_pass(active_pass.pass_id, extra_sec=60)


def test_concurrent_emergency_pass_activation_respects_cap(tmp_path: Path) -> None:
    db, controller, clock = _new_controller(tmp_path)
    session, _ = controller.start_session(3600, _default_rules(), max_passes=2)

    first = controller.activate_emergency_pass(
        session.session_id, request_id="req-1", target_domain="mail.google.com"
    ).emergency_pass
    clock.advance(10)
    controller.expire_emergency_pass(first.pass_id)
    assert controller.get_session(session.session_id).passes_used == 1

    barrier = threading.Barrier(2)
    outcomes: list[object] = []
    outcomes_lock = threading.Lock()

    def worker(req_id: str) -> None:
        barrier.wait()
        try:
            result = controller.activate_emergency_pass(
                session.session_id,
                request_id=req_id,
                target_domain="mail.google.com",
            )
            with outcomes_lock:
                outcomes.append(result)
        except Exception as exc:  # pragma: no cover - asserted below
            with outcomes_lock:
                outcomes.append(exc)

    t1 = threading.Thread(target=worker, args=("req-race-a",))
    t2 = threading.Thread(target=worker, args=("req-race-b",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert not t1.is_alive() and not t2.is_alive()

    successes = [item for item in outcomes if not isinstance(item, Exception)]
    conflicts = [item for item in outcomes if isinstance(item, ConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert len(outcomes) == 2

    assert controller.get_session(session.session_id).passes_used == 2
    with db.read_connection() as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM emergency_passes").fetchone()[0] == 2
        )
