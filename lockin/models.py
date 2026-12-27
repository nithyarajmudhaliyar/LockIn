"""Core domain models, enums, and exceptions for LockIn."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TypeVar

MAX_EMERGENCY_PASSES = 2
PASS_DURATION_SEC = 300

_UTC_ZERO = timedelta(0)
_EnumT = TypeVar("_EnumT", bound=StrEnum)


class LockInError(Exception):
    """Base exception for LockIn domain errors."""


class ValidationError(LockInError):
    """Raised when domain model fields or inputs violate invariants."""


class ConflictError(LockInError):
    """Raised when an operation conflicts with current session or pass state."""


class NotFoundError(LockInError):
    """Raised when a requested domain record does not exist."""


class SessionStatus(StrEnum):
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    OVERRIDDEN = "OVERRIDDEN"


class RuleTargetType(StrEnum):
    APP = "APP"
    PWA = "PWA"
    TAB_URL = "TAB_URL"
    DOMAIN = "DOMAIN"


class PassStatus(StrEnum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    EXTENDED = "EXTENDED"


class EventType(StrEnum):
    BLOCKED_APP = "BLOCKED_APP"
    BLOCKED_TAB = "BLOCKED_TAB"
    PASS_STARTED = "PASS_STARTED"
    PASS_EXPIRED = "PASS_EXPIRED"
    REDIRECT_TIMED = "REDIRECT_TIMED"
    OVERRIDE_USED = "OVERRIDE_USED"


def _require_non_empty_str(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a non-empty string.")
    stripped = value.strip()
    if not stripped:
        raise ValidationError(f"{field_name} must not be empty.")
    return stripped


def _normalize_optional_str(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string or None.")
    stripped = value.strip()
    return stripped or None


def _require_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer.")
    return value


def _require_enum(value: object, enum_cls: type[_EnumT], field_name: str) -> _EnumT:
    if not isinstance(value, enum_cls):
        raise ValidationError(f"{field_name} must be a valid {enum_cls.__name__}.")
    return value


def _require_utc_datetime(value: object, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValidationError(f"{field_name} must be a timezone-aware UTC datetime.")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset != _UTC_ZERO:
        raise ValidationError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value


@dataclass
class FocusSession:
    """Represents a locked focus session."""

    session_id: str
    status: SessionStatus
    duration_sec: int
    started_at: datetime
    ends_at: datetime
    max_passes: int = MAX_EMERGENCY_PASSES
    passes_used: int = 0
    override_reason: str | None = None

    def __post_init__(self) -> None:
        self.session_id = _require_non_empty_str(self.session_id, "session_id")
        self.status = _require_enum(self.status, SessionStatus, "status")
        self.duration_sec = _require_int(self.duration_sec, "duration_sec")
        self.started_at = _require_utc_datetime(self.started_at, "started_at")
        self.ends_at = _require_utc_datetime(self.ends_at, "ends_at")
        self.max_passes = _require_int(self.max_passes, "max_passes")
        self.passes_used = _require_int(self.passes_used, "passes_used")
        self.override_reason = _normalize_optional_str(
            self.override_reason, "override_reason"
        )

        if self.duration_sec <= 0:
            raise ValidationError("duration_sec must be greater than 0.")
        if self.max_passes < 0:
            raise ValidationError("max_passes must be >= 0.")
        if not (0 <= self.passes_used <= self.max_passes):
            raise ValidationError("passes_used must satisfy 0 <= passes_used <= max_passes.")
        if self.ends_at <= self.started_at:
            raise ValidationError("ends_at must be after started_at.")
        if self.status == SessionStatus.OVERRIDDEN and self.override_reason is None:
            raise ValidationError(
                "override_reason must be non-empty when status is OVERRIDDEN."
            )


@dataclass
class AllowlistRule:
    """Represents one allowed app, PWA, tab URL, or domain for a session."""

    rule_id: str
    session_id: str
    target_type: RuleTargetType
    target_value: str
    display_name: str

    def __post_init__(self) -> None:
        self.rule_id = _require_non_empty_str(self.rule_id, "rule_id")
        self.session_id = _require_non_empty_str(self.session_id, "session_id")
        self.target_type = _require_enum(
            self.target_type, RuleTargetType, "target_type"
        )
        self.target_value = _require_non_empty_str(self.target_value, "target_value")
        self.display_name = _require_non_empty_str(self.display_name, "display_name")


@dataclass
class EmergencyPass:
    """Represents a temporary non-chaining emergency pass inside a focus session."""

    pass_id: str
    session_id: str
    request_id: str
    started_at: datetime
    expires_at: datetime
    status: PassStatus
    target_domain: str | None = None
    target_bundle_id: str | None = None
    override_reason: str | None = None

    def __post_init__(self) -> None:
        self.pass_id = _require_non_empty_str(self.pass_id, "pass_id")
        self.session_id = _require_non_empty_str(self.session_id, "session_id")
        self.request_id = _require_non_empty_str(self.request_id, "request_id")
        self.started_at = _require_utc_datetime(self.started_at, "started_at")
        self.expires_at = _require_utc_datetime(self.expires_at, "expires_at")
        self.status = _require_enum(self.status, PassStatus, "status")
        self.target_domain = _normalize_optional_str(
            self.target_domain, "target_domain"
        )
        self.target_bundle_id = _normalize_optional_str(
            self.target_bundle_id, "target_bundle_id"
        )
        self.override_reason = _normalize_optional_str(
            self.override_reason, "override_reason"
        )

        if self.target_domain is None and self.target_bundle_id is None:
            raise ValidationError(
                "At least one of target_domain or target_bundle_id is required."
            )
        if self.expires_at <= self.started_at:
            raise ValidationError("expires_at must be after started_at.")


@dataclass
class SessionEvent:
    """Represents a local privacy-safe audit event recorded during a session."""

    event_id: str
    session_id: str
    event_type: EventType
    target_label: str
    created_at: datetime

    def __post_init__(self) -> None:
        self.event_id = _require_non_empty_str(self.event_id, "event_id")
        self.session_id = _require_non_empty_str(self.session_id, "session_id")
        self.event_type = _require_enum(self.event_type, EventType, "event_type")
        self.target_label = _require_non_empty_str(self.target_label, "target_label")
        self.created_at = _require_utc_datetime(self.created_at, "created_at")
