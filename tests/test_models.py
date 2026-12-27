"""Unit tests for LockIn domain models, enums, and exceptions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import StrEnum

import pytest

from lockin.models import (
    AllowlistRule,
    ConflictError,
    EmergencyPass,
    EventType,
    FocusSession,
    LockInError,
    MAX_EMERGENCY_PASSES,
    NotFoundError,
    PASS_DURATION_SEC,
    PassStatus,
    RuleTargetType,
    SessionEvent,
    SessionStatus,
    ValidationError,
)


def _utc(hour: int = 10, minute: int = 0) -> datetime:
    return datetime(2026, 12, 27, hour, minute, tzinfo=timezone.utc)


def test_exception_hierarchy() -> None:
    assert issubclass(ValidationError, LockInError)
    assert issubclass(ConflictError, LockInError)
    assert issubclass(NotFoundError, LockInError)


def test_enums_match_architecture_contract() -> None:
    assert issubclass(SessionStatus, StrEnum)
    assert issubclass(RuleTargetType, StrEnum)
    assert issubclass(PassStatus, StrEnum)
    assert issubclass(EventType, StrEnum)

    assert [s.value for s in SessionStatus] == ["ACTIVE", "COMPLETED", "OVERRIDDEN"]
    assert [t.value for t in RuleTargetType] == ["APP", "PWA", "TAB_URL", "DOMAIN"]
    assert [s.value for s in PassStatus] == ["ACTIVE", "EXPIRED", "EXTENDED"]
    assert [e.value for e in EventType] == [
        "BLOCKED_APP",
        "BLOCKED_TAB",
        "PASS_STARTED",
        "PASS_EXPIRED",
        "REDIRECT_TIMED",
        "OVERRIDE_USED",
    ]
    assert MAX_EMERGENCY_PASSES == 2
    assert PASS_DURATION_SEC == 300


def test_valid_focus_session_defaults_and_overridden() -> None:
    start = _utc(10, 0)
    end = _utc(11, 0)

    session = FocusSession(
        session_id="sess-1",
        status=SessionStatus.ACTIVE,
        duration_sec=3600,
        started_at=start,
        ends_at=end,
    )
    assert session.max_passes == 2
    assert session.passes_used == 0
    assert session.override_reason is None

    overridden = FocusSession(
        session_id="  sess-2  ",
        status=SessionStatus.OVERRIDDEN,
        duration_sec=1800,
        started_at=start,
        ends_at=start + timedelta(seconds=1800),
        max_passes=2,
        passes_used=2,
        override_reason="  Urgent production incident  ",
    )
    assert overridden.session_id == "sess-2"
    assert overridden.override_reason == "Urgent production incident"


def test_valid_allowlist_rule_strips_strings() -> None:
    rule = AllowlistRule(
        rule_id="  rule-1 ",
        session_id=" sess-1 ",
        target_type=RuleTargetType.APP,
        target_value="  com.microsoft.VSCode  ",
        display_name="  VS Code  ",
    )
    assert rule.rule_id == "rule-1"
    assert rule.session_id == "sess-1"
    assert rule.target_value == "com.microsoft.VSCode"
    assert rule.display_name == "VS Code"


def test_valid_emergency_pass_variants() -> None:
    start = _utc(10, 15)
    expires = start + timedelta(seconds=PASS_DURATION_SEC)

    domain_only = EmergencyPass(
        pass_id="pass-1",
        session_id="sess-1",
        request_id="req-1",
        started_at=start,
        expires_at=expires,
        status=PassStatus.ACTIVE,
        target_domain="  mail.google.com  ",
        target_bundle_id="   ",
    )
    assert domain_only.target_domain == "mail.google.com"
    assert domain_only.target_bundle_id is None

    bundle_only = EmergencyPass(
        pass_id="pass-2",
        session_id="sess-1",
        request_id="req-2",
        started_at=start,
        expires_at=expires,
        status=PassStatus.EXTENDED,
        target_bundle_id="com.google.Chrome.app.gmail",
        override_reason="  Waiting on recruiter email  ",
    )
    assert bundle_only.target_domain is None
    assert bundle_only.target_bundle_id == "com.google.Chrome.app.gmail"
    assert bundle_only.override_reason == "Waiting on recruiter email"

    both = EmergencyPass(
        pass_id="pass-3",
        session_id="sess-1",
        request_id="req-3",
        started_at=start,
        expires_at=expires,
        status=PassStatus.EXPIRED,
        target_domain="mail.google.com",
        target_bundle_id="com.google.Chrome.app.gmail",
    )
    assert both.target_domain == "mail.google.com"
    assert both.target_bundle_id == "com.google.Chrome.app.gmail"


def test_valid_session_event_strips_label() -> None:
    event = SessionEvent(
        event_id="evt-1",
        session_id="sess-1",
        event_type=EventType.BLOCKED_TAB,
        target_label="  youtube.com  ",
        created_at=_utc(10, 5),
    )
    assert event.target_label == "youtube.com"


@pytest.mark.parametrize("duration_sec", [0, -1, -3600, True])
def test_focus_session_invalid_duration(duration_sec: int) -> None:
    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status=SessionStatus.ACTIVE,
            duration_sec=duration_sec,
            started_at=_utc(10, 0),
            ends_at=_utc(11, 0),
        )


@pytest.mark.parametrize(
    ("max_passes", "passes_used"),
    [(-1, 0), (2, -1), (2, 3), (0, 1)],
)
def test_focus_session_invalid_pass_counts(max_passes: int, passes_used: int) -> None:
    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status=SessionStatus.ACTIVE,
            duration_sec=3600,
            started_at=_utc(10, 0),
            ends_at=_utc(11, 0),
            max_passes=max_passes,
            passes_used=passes_used,
        )


@pytest.mark.parametrize("override_reason", [None, "", "   "])
def test_focus_session_overridden_requires_reason(override_reason: str | None) -> None:
    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status=SessionStatus.OVERRIDDEN,
            duration_sec=3600,
            started_at=_utc(10, 0),
            ends_at=_utc(11, 0),
            override_reason=override_reason,
        )


@pytest.mark.parametrize("ends_at", [_utc(10, 0), _utc(9, 59)])
def test_focus_session_ends_at_must_follow_started_at(ends_at: datetime) -> None:
    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status=SessionStatus.ACTIVE,
            duration_sec=3600,
            started_at=_utc(10, 0),
            ends_at=ends_at,
        )


def test_focus_session_requires_utc_aware_datetimes_and_valid_enum() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    naive_start = datetime(2026, 12, 27, 10, 0)
    non_utc_start = datetime(2026, 12, 27, 10, 0, tzinfo=ist)

    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status=SessionStatus.ACTIVE,
            duration_sec=3600,
            started_at=naive_start,
            ends_at=_utc(11, 0),
        )
    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status=SessionStatus.ACTIVE,
            duration_sec=3600,
            started_at=non_utc_start,
            ends_at=_utc(11, 0),
        )
    with pytest.raises(ValidationError):
        FocusSession(
            session_id="sess-1",
            status="ACTIVE",  # type: ignore[arg-type]
            duration_sec=3600,
            started_at=_utc(10, 0),
            ends_at=_utc(11, 0),
        )


@pytest.mark.parametrize(
    ("target_value", "display_name"),
    [("", "VS Code"), ("   ", "VS Code"), ("com.microsoft.VSCode", ""), ("com.microsoft.VSCode", "   ")],
)
def test_allowlist_rule_rejects_blank_fields(
    target_value: str, display_name: str
) -> None:
    with pytest.raises(ValidationError):
        AllowlistRule(
            rule_id="rule-1",
            session_id="sess-1",
            target_type=RuleTargetType.APP,
            target_value=target_value,
            display_name=display_name,
        )


def test_allowlist_rule_rejects_invalid_target_type() -> None:
    with pytest.raises(ValidationError):
        AllowlistRule(
            rule_id="rule-1",
            session_id="sess-1",
            target_type="UNKNOWN",  # type: ignore[arg-type]
            target_value="example.com",
            display_name="Example",
        )


@pytest.mark.parametrize(
    ("target_domain", "target_bundle_id"),
    [(None, None), ("", ""), ("   ", None), (None, "   ")],
)
def test_emergency_pass_requires_at_least_one_target(
    target_domain: str | None, target_bundle_id: str | None
) -> None:
    with pytest.raises(ValidationError):
        EmergencyPass(
            pass_id="pass-1",
            session_id="sess-1",
            request_id="req-1",
            started_at=_utc(10, 0),
            expires_at=_utc(10, 5),
            status=PassStatus.ACTIVE,
            target_domain=target_domain,
            target_bundle_id=target_bundle_id,
        )


@pytest.mark.parametrize("request_id", ["", "   "])
def test_emergency_pass_requires_request_id(request_id: str) -> None:
    with pytest.raises(ValidationError):
        EmergencyPass(
            pass_id="pass-1",
            session_id="sess-1",
            request_id=request_id,
            started_at=_utc(10, 0),
            expires_at=_utc(10, 5),
            status=PassStatus.ACTIVE,
            target_domain="mail.google.com",
        )


@pytest.mark.parametrize("expires_at", [_utc(10, 0), _utc(9, 55)])
def test_emergency_pass_expires_at_must_follow_started_at(expires_at: datetime) -> None:
    with pytest.raises(ValidationError):
        EmergencyPass(
            pass_id="pass-1",
            session_id="sess-1",
            request_id="req-1",
            started_at=_utc(10, 0),
            expires_at=expires_at,
            status=PassStatus.ACTIVE,
            target_domain="mail.google.com",
        )


@pytest.mark.parametrize("target_label", ["", "   "])
def test_session_event_requires_non_empty_target_label(target_label: str) -> None:
    with pytest.raises(ValidationError):
        SessionEvent(
            event_id="evt-1",
            session_id="sess-1",
            event_type=EventType.BLOCKED_APP,
            target_label=target_label,
            created_at=_utc(10, 5),
        )


def test_session_event_rejects_naive_datetime_and_invalid_type() -> None:
    with pytest.raises(ValidationError):
        SessionEvent(
            event_id="evt-1",
            session_id="sess-1",
            event_type=EventType.PASS_STARTED,
            target_label="mail.google.com",
            created_at=datetime(2026, 12, 27, 10, 5),
        )
    with pytest.raises(ValidationError):
        SessionEvent(
            event_id="evt-1",
            session_id="sess-1",
            event_type="INVALID",  # type: ignore[arg-type]
            target_label="mail.google.com",
            created_at=_utc(10, 5),
        )
