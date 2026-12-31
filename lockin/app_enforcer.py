"""macOS app/PWA discovery, activation listener, and non-destructive focus guard for LockIn."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
import sys
import tempfile
import time

from lockin.controller import AllowlistRuleInput, SessionController
from lockin.models import (
    AllowlistRule,
    ConflictError,
    EmergencyPass,
    EventType,
    PassStatus,
    RuleTargetType,
    SessionStatus,
    ValidationError,
)
from lockin.permissions import CHROME_BUNDLE_ID
from lockin.storage import Database

CHROME_PWA_BUNDLE_PREFIX = "com.google.Chrome.app."
_UTC_ZERO = timedelta(0)
_WATCH_POLL_INTERVAL_SEC = 0.1


@dataclass(frozen=True)
class RunningAppInfo:
    """Snapshot of a user-facing running macOS application or Chrome PWA."""

    bundle_id: str
    display_name: str
    pid: int
    target_type: RuleTargetType
    is_active: bool = False

    def to_rule_input(self) -> AllowlistRuleInput:
        """Convert this discovered app/PWA into a session allowlist rule input."""
        return AllowlistRuleInput(
            target_type=self.target_type,
            target_value=self.bundle_id,
            display_name=self.display_name,
        )


@dataclass(frozen=True)
class AppActivationEvent:
    """Normalized foreground app or Chrome PWA activation event."""

    app: RunningAppInfo
    occurred_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.occurred_at, datetime):
            raise ValidationError("occurred_at must be a timezone-aware UTC datetime.")
        offset = self.occurred_at.utcoffset()
        if self.occurred_at.tzinfo is None or offset is None or offset != _UTC_ZERO:
            raise ValidationError("occurred_at must be a timezone-aware UTC datetime.")


class EnforcementDecision(StrEnum):
    ALLOWED = "ALLOWED"
    HIDDEN = "HIDDEN"
    IGNORED = "IGNORED"


@dataclass(frozen=True)
class AppEnforcementResult:
    """Outcome of enforcing allowlist rules on a foreground activation event."""

    decision: EnforcementDecision
    app: RunningAppInfo
    occurred_at: datetime
    hidden_ok: bool = False
    snap_back_bundle_id: str | None = None
    snap_back_ok: bool = False
    latency_ms: float | None = None


def classify_app_target_type(bundle_id: str) -> RuleTargetType:
    """Classify a bundle identifier as a Chrome PWA shim or regular macOS app."""
    if bundle_id.startswith(CHROME_PWA_BUNDLE_PREFIX):
        return RuleTargetType.PWA
    return RuleTargetType.APP


def derive_allowed_bundle_ids(
    rules: Sequence[AllowlistRule],
    active_pass: EmergencyPass | None = None,
) -> set[str]:
    """Compute effective allowed bundle IDs from session rules and any active pass."""
    allowed: set[str] = set()
    for rule in rules:
        if rule.target_type in (RuleTargetType.APP, RuleTargetType.PWA):
            allowed.add(rule.target_value)
        elif rule.target_type in (RuleTargetType.TAB_URL, RuleTargetType.DOMAIN):
            allowed.add(CHROME_BUNDLE_ID)

    if active_pass is not None and active_pass.status in (
        PassStatus.ACTIVE,
        PassStatus.EXTENDED,
    ):
        if active_pass.target_bundle_id is not None:
            allowed.add(active_pass.target_bundle_id)
        if active_pass.target_domain is not None:
            allowed.add(CHROME_BUNDLE_ID)

    return allowed


def _default_running_apps_provider() -> Sequence[object]:
    if sys.platform != "darwin":
        raise OSError("Running app discovery is only supported on macOS.")
    from AppKit import NSWorkspace

    return NSWorkspace.sharedWorkspace().runningApplications()


def _default_regular_activation_policy() -> int:
    if sys.platform != "darwin":
        raise OSError("Running app discovery is only supported on macOS.")
    from AppKit import NSApplicationActivationPolicyRegular

    return int(NSApplicationActivationPolicyRegular)


def _default_notification_center_provider() -> object:
    if sys.platform != "darwin":
        raise OSError("App activation listener is only supported on macOS.")
    from AppKit import NSWorkspace

    return NSWorkspace.sharedWorkspace().notificationCenter()


def _default_notification_name() -> str:
    if sys.platform != "darwin":
        raise OSError("App activation listener is only supported on macOS.")
    from AppKit import NSWorkspaceDidActivateApplicationNotification

    return str(NSWorkspaceDidActivateApplicationNotification)


def _default_app_user_info_key() -> str:
    if sys.platform != "darwin":
        raise OSError("App activation listener is only supported on macOS.")
    from AppKit import NSWorkspaceApplicationKey

    return str(NSWorkspaceApplicationKey)


def _default_activate_options() -> int:
    if sys.platform != "darwin":
        raise OSError("App activation is only supported on macOS.")
    from AppKit import NSApplicationActivateIgnoringOtherApps

    return int(NSApplicationActivateIgnoringOtherApps)


def _normalize_bundle_ids(
    bundle_ids: Collection[str],
    field_name: str,
    *,
    require_non_empty: bool,
) -> frozenset[str]:
    normalized: set[str] = set()
    for item in bundle_ids:
        if not isinstance(item, str):
            raise ValidationError(f"{field_name} entries must be strings.")
        stripped = item.strip()
        if stripped:
            normalized.add(stripped)
    if require_non_empty and not normalized:
        raise ValidationError(
            f"{field_name} must contain at least one non-empty bundle ID."
        )
    return frozenset(normalized)


def running_app_from_ns_app(
    ns_app: object,
    *,
    regular_activation_policy: int | None = None,
) -> RunningAppInfo | None:
    """Convert an NSRunningApplication-like object into RunningAppInfo, or None if ignored."""
    if ns_app is None:
        return None
    if bool(ns_app.isTerminated()):
        return None

    target_policy = (
        regular_activation_policy
        if regular_activation_policy is not None
        else _default_regular_activation_policy()
    )
    if ns_app.activationPolicy() != target_policy:
        return None

    raw_bundle_id = ns_app.bundleIdentifier()
    if not isinstance(raw_bundle_id, str):
        return None
    bundle_id = raw_bundle_id.strip()
    if not bundle_id:
        return None

    raw_name = ns_app.localizedName()
    display_name = (
        raw_name.strip()
        if isinstance(raw_name, str) and raw_name.strip()
        else bundle_id
    )
    return RunningAppInfo(
        bundle_id=bundle_id,
        display_name=display_name,
        pid=int(ns_app.processIdentifier()),
        target_type=classify_app_target_type(bundle_id),
        is_active=bool(ns_app.isActive()),
    )


def _should_replace(existing: RunningAppInfo, candidate: RunningAppInfo) -> bool:
    if candidate.is_active != existing.is_active:
        return candidate.is_active
    return candidate.pid < existing.pid


def discover_running_apps(
    *,
    running_apps_provider: Callable[[], Sequence[object]] | None = None,
    regular_activation_policy: int | None = None,
    exclude_bundle_ids: Collection[str] = frozenset(),
) -> list[RunningAppInfo]:
    """Return deduplicated, sorted user-facing macOS apps and Chrome PWAs."""
    apps = (
        running_apps_provider()
        if running_apps_provider is not None
        else _default_running_apps_provider()
    )
    target_policy = (
        regular_activation_policy
        if regular_activation_policy is not None
        else _default_regular_activation_policy()
    )
    excluded = frozenset(exclude_bundle_ids)

    by_bundle_id: dict[str, RunningAppInfo] = {}
    for app in apps:
        candidate = running_app_from_ns_app(
            app, regular_activation_policy=target_policy
        )
        if candidate is None or candidate.bundle_id in excluded:
            continue

        existing = by_bundle_id.get(candidate.bundle_id)
        if existing is None or _should_replace(existing, candidate):
            by_bundle_id[candidate.bundle_id] = candidate

    return sorted(
        by_bundle_id.values(),
        key=lambda item: (item.display_name.casefold(), item.bundle_id),
    )


class ForegroundAppListener:
    """Listens for foreground macOS app and Chrome PWA activations via NSWorkspace."""

    def __init__(
        self,
        on_activate: Callable[[AppActivationEvent], None],
        *,
        notification_center_provider: Callable[[], object] | None = None,
        notification_name: str | None = None,
        app_user_info_key: str | None = None,
        regular_activation_policy: int | None = None,
        clock: Callable[[], datetime] | None = None,
        exclude_bundle_ids: Collection[str] = (),
        on_activate_with_ns_app: Callable[[AppActivationEvent, object], None] | None = None,
    ) -> None:
        self._on_activate = on_activate
        self._on_activate_with_ns_app = on_activate_with_ns_app
        self._notification_center_provider = (
            notification_center_provider
            if notification_center_provider is not None
            else _default_notification_center_provider
        )
        self._notification_name = notification_name
        self._app_user_info_key = app_user_info_key
        self._regular_activation_policy = regular_activation_policy
        self._clock = (
            clock if clock is not None else (lambda: datetime.now(timezone.utc))
        )
        self._exclude_bundle_ids = frozenset(exclude_bundle_ids)
        self._notification_center: object | None = None
        self._observer_token: object | None = None

    @property
    def is_running(self) -> bool:
        return self._observer_token is not None

    def _get_notification_name(self) -> str:
        if self._notification_name is None:
            self._notification_name = _default_notification_name()
        return self._notification_name

    def _get_app_user_info_key(self) -> str:
        if self._app_user_info_key is None:
            self._app_user_info_key = _default_app_user_info_key()
        return self._app_user_info_key

    def start(self) -> None:
        """Register the activation observer idempotently."""
        if self._observer_token is not None:
            return
        center = self._notification_center_provider()
        name = self._get_notification_name()
        token = center.addObserverForName_object_queue_usingBlock_(
            name,
            None,
            None,
            self.handle_notification,
        )
        self._notification_center = center
        self._observer_token = token

    def stop(self) -> None:
        """Unregister the activation observer idempotently."""
        token = self._observer_token
        center = self._notification_center
        self._observer_token = None
        self._notification_center = None
        if center is not None and token is not None:
            center.removeObserver_(token)

    def __enter__(self) -> ForegroundAppListener:
        self.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()

    def handle_notification(self, notification: object) -> None:
        """Extract the activated app from an NSNotification and invoke on_activate."""
        if notification is None:
            return
        user_info = notification.userInfo()
        if not user_info or not hasattr(user_info, "get"):
            return
        ns_app = user_info.get(self._get_app_user_info_key())
        if ns_app is None:
            return
        info = running_app_from_ns_app(
            ns_app, regular_activation_policy=self._regular_activation_policy
        )
        if info is None or info.bundle_id in self._exclude_bundle_ids:
            return
        event = AppActivationEvent(app=info, occurred_at=self._clock())
        self._on_activate(event)
        if self._on_activate_with_ns_app is not None:
            self._on_activate_with_ns_app(event, ns_app)


def format_activation_event(event: AppActivationEvent) -> str:
    """Format one foreground app activation event for CLI output."""
    ts = event.occurred_at.isoformat(timespec="milliseconds")
    return (
        f"{ts} | {event.app.display_name} ({event.app.bundle_id}) "
        f"[{event.app.target_type.value}]"
    )


class AppFocusGuard:
    """Non-destructively hides unallowed apps/PWAs and snaps focus back."""

    def __init__(
        self,
        allowed_bundle_ids: Collection[str],
        *,
        self_bundle_ids: Collection[str] = (),
        running_apps_provider: Callable[[], Sequence[object]] | None = None,
        regular_activation_policy: int | None = None,
        activate_options: int | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        self._allowed_bundle_ids = _normalize_bundle_ids(
            allowed_bundle_ids, "allowed_bundle_ids", require_non_empty=True
        )
        self._self_bundle_ids = _normalize_bundle_ids(
            self_bundle_ids, "self_bundle_ids", require_non_empty=False
        )
        self._running_apps_provider = (
            running_apps_provider
            if running_apps_provider is not None
            else _default_running_apps_provider
        )
        self._regular_activation_policy = regular_activation_policy
        self._activate_options = activate_options
        self._monotonic_clock = (
            monotonic_clock if monotonic_clock is not None else time.monotonic
        )
        self._last_allowed_bundle_id: str | None = None

    @property
    def allowed_bundle_ids(self) -> frozenset[str]:
        return self._allowed_bundle_ids

    @property
    def last_allowed_bundle_id(self) -> str | None:
        return self._last_allowed_bundle_id

    def update_allowed_bundle_ids(self, bundle_ids: Collection[str]) -> None:
        """Replace allowed bundle IDs dynamically (e.g., for Emergency Passes)."""
        normalized = _normalize_bundle_ids(
            bundle_ids, "allowed_bundle_ids", require_non_empty=True
        )
        self._allowed_bundle_ids = normalized
        if self._last_allowed_bundle_id not in normalized:
            self._last_allowed_bundle_id = None

    def _get_activate_options(self) -> int:
        if self._activate_options is None:
            self._activate_options = _default_activate_options()
        return self._activate_options

    def _find_running_candidates(self) -> list[tuple[RunningAppInfo, object]]:
        target_policy = (
            self._regular_activation_policy
            if self._regular_activation_policy is not None
            else _default_regular_activation_policy()
        )
        by_bundle_id: dict[str, tuple[RunningAppInfo, object]] = {}
        for ns_obj in self._running_apps_provider():
            info = running_app_from_ns_app(
                ns_obj, regular_activation_policy=target_policy
            )
            if info is None:
                continue
            existing = by_bundle_id.get(info.bundle_id)
            if existing is None or _should_replace(existing[0], info):
                by_bundle_id[info.bundle_id] = (info, ns_obj)
        return list(by_bundle_id.values())

    @staticmethod
    def _select_target_ns_app(
        event_app: RunningAppInfo,
        passed_ns_app: object | None,
        candidates: Sequence[tuple[RunningAppInfo, object]],
    ) -> object | None:
        if passed_ns_app is not None:
            return passed_ns_app
        for info, ns_obj in candidates:
            if info.bundle_id == event_app.bundle_id and info.pid == event_app.pid:
                return ns_obj
        for info, ns_obj in candidates:
            if info.bundle_id == event_app.bundle_id:
                return ns_obj
        return None

    def _select_snap_back_target(
        self,
        candidates: Sequence[tuple[RunningAppInfo, object]],
    ) -> tuple[RunningAppInfo, object] | None:
        allowed_candidates = [
            entry
            for entry in candidates
            if entry[0].bundle_id in self._allowed_bundle_ids
        ]
        if not allowed_candidates:
            return None
        if self._last_allowed_bundle_id is not None:
            for entry in allowed_candidates:
                if entry[0].bundle_id == self._last_allowed_bundle_id:
                    return entry
        return min(
            allowed_candidates,
            key=lambda entry: (entry[0].display_name.casefold(), entry[0].bundle_id),
        )

    def enforce_event(
        self,
        event: AppActivationEvent,
        *,
        ns_app: object | None = None,
    ) -> AppEnforcementResult:
        """Apply allowlist enforcement non-destructively (hide only, never terminate)."""
        bundle_id = event.app.bundle_id
        if bundle_id in self._self_bundle_ids:
            return AppEnforcementResult(
                decision=EnforcementDecision.IGNORED,
                app=event.app,
                occurred_at=event.occurred_at,
            )

        if bundle_id in self._allowed_bundle_ids:
            self._last_allowed_bundle_id = bundle_id
            return AppEnforcementResult(
                decision=EnforcementDecision.ALLOWED,
                app=event.app,
                occurred_at=event.occurred_at,
            )

        started = self._monotonic_clock()
        try:
            candidates = self._find_running_candidates()
        except Exception:
            candidates = []

        target_ns_app = self._select_target_ns_app(event.app, ns_app, candidates)
        hidden_ok = False
        if target_ns_app is not None:
            try:
                hidden_ok = bool(target_ns_app.hide())
            except Exception:
                hidden_ok = False

        snap_back_bundle_id: str | None = None
        snap_back_ok = False
        snap_target = self._select_snap_back_target(candidates)
        if snap_target is not None:
            snap_info, snap_ns_app = snap_target
            snap_back_bundle_id = snap_info.bundle_id
            try:
                snap_back_ok = bool(
                    snap_ns_app.activateWithOptions_(self._get_activate_options())
                )
            except Exception:
                snap_back_ok = False

        latency_ms = max(0.0, (self._monotonic_clock() - started) * 1000.0)
        return AppEnforcementResult(
            decision=EnforcementDecision.HIDDEN,
            app=event.app,
            occurred_at=event.occurred_at,
            hidden_ok=hidden_ok,
            snap_back_bundle_id=snap_back_bundle_id,
            snap_back_ok=snap_back_ok,
            latency_ms=latency_ms,
        )


class AppEnforcer:
    """Coordinates SessionController, ForegroundAppListener, and AppFocusGuard."""

    def __init__(
        self,
        controller: SessionController,
        *,
        self_bundle_ids: Collection[str] = (),
        on_enforcement: Callable[[AppEnforcementResult], None] | None = None,
        running_apps_provider: Callable[[], Sequence[object]] | None = None,
        notification_center_provider: Callable[[], object] | None = None,
        notification_name: str | None = None,
        app_user_info_key: str | None = None,
        regular_activation_policy: int | None = None,
        activate_options: int | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        self._controller = controller
        self._self_bundle_ids = _normalize_bundle_ids(
            self_bundle_ids, "self_bundle_ids", require_non_empty=False
        )
        self._on_enforcement = on_enforcement
        self._running_apps_provider = running_apps_provider
        self._notification_center_provider = notification_center_provider
        self._notification_name = notification_name
        self._app_user_info_key = app_user_info_key
        self._regular_activation_policy = regular_activation_policy
        self._activate_options = activate_options
        self._clock = clock
        self._monotonic_clock = monotonic_clock
        self._session_id: str | None = None
        self._guard: AppFocusGuard | None = None
        self._listener: ForegroundAppListener | None = None

    @property
    def is_running(self) -> bool:
        return self._listener is not None and self._listener.is_running

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def _compute_allowed_bundle_ids(self, session_id: str) -> set[str]:
        rules = self._controller.get_session_rules(session_id)
        active_pass = self._controller.get_active_pass(session_id)
        return derive_allowed_bundle_ids(rules, active_pass)

    def start(self, session_id: str) -> None:
        """Start enforcing the allowlist for an ACTIVE session."""
        if self.is_running:
            if self._session_id == session_id:
                self.refresh_allowlist()
                return
            raise ConflictError(
                f"AppEnforcer is already running for session {self._session_id}."
            )

        session = self._controller.get_session(session_id)
        if session.status != SessionStatus.ACTIVE:
            raise ConflictError(
                f"Cannot start app enforcement for session in status {session.status}."
            )

        allowed = self._compute_allowed_bundle_ids(session.session_id)
        guard = AppFocusGuard(
            allowed,
            self_bundle_ids=self._self_bundle_ids,
            running_apps_provider=self._running_apps_provider,
            regular_activation_policy=self._regular_activation_policy,
            activate_options=self._activate_options,
            monotonic_clock=self._monotonic_clock,
        )
        listener = ForegroundAppListener(
            on_activate=lambda _event: None,
            on_activate_with_ns_app=self._handle_activation,
            notification_center_provider=self._notification_center_provider,
            notification_name=self._notification_name,
            app_user_info_key=self._app_user_info_key,
            regular_activation_policy=self._regular_activation_policy,
            clock=self._clock,
        )
        self._session_id = session.session_id
        self._guard = guard
        self._listener = listener
        try:
            listener.start()
        except Exception:
            self._session_id = None
            self._guard = None
            self._listener = None
            raise

    def refresh_allowlist(self) -> frozenset[str]:
        """Re-read session rules and active pass from the controller and update guard."""
        if not self.is_running or self._session_id is None or self._guard is None:
            raise ConflictError("AppEnforcer is not running.")
        allowed = self._compute_allowed_bundle_ids(self._session_id)
        self._guard.update_allowed_bundle_ids(allowed)
        return self._guard.allowed_bundle_ids

    def _handle_activation(self, event: AppActivationEvent, ns_app: object) -> None:
        guard = self._guard
        session_id = self._session_id
        if guard is None or session_id is None:
            return

        result = guard.enforce_event(event, ns_app=ns_app)
        if result.decision == EnforcementDecision.HIDDEN:
            try:
                self._controller.log_event(
                    session_id,
                    EventType.BLOCKED_APP,
                    result.app.bundle_id,
                )
            except Exception:
                pass

        if self._on_enforcement is not None:
            try:
                self._on_enforcement(result)
            except Exception:
                pass

    def stop(self) -> None:
        """Stop listening and clear active enforcement state idempotently."""
        listener = self._listener
        self._listener = None
        self._guard = None
        self._session_id = None
        if listener is not None:
            listener.stop()

    def __enter__(self) -> AppEnforcer:
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()


def format_running_apps(apps: Sequence[RunningAppInfo]) -> str:
    """Format discovered apps and Chrome PWAs into grouped CLI output."""
    regular_apps = [app for app in apps if app.target_type == RuleTargetType.APP]
    pwas = [app for app in apps if app.target_type == RuleTargetType.PWA]

    lines: list[str] = ["LockIn Running Apps & Chrome PWAs"]
    for heading, group in (("Apps", regular_apps), ("Chrome PWAs", pwas)):
        lines.append(f"\n{heading} ({len(group)}):")
        if not group:
            lines.append("  (none)")
            continue
        for app in group:
            active_marker = " [active]" if app.is_active else ""
            lines.append(
                f"  - {app.display_name} ({app.bundle_id}) "
                f"[{app.target_type.value}]{active_marker}"
            )
    return "\n".join(lines)


def _watch_foreground_apps(duration_sec: float) -> int:
    from Foundation import NSDate, NSRunLoop

    def _on_activate(event: AppActivationEvent) -> None:
        print(format_activation_event(event), flush=True)

    run_loop = NSRunLoop.currentRunLoop()
    deadline = time.monotonic() + duration_sec if duration_sec > 0 else None
    mode = (
        f"for {duration_sec:.1f}s" if duration_sec > 0 else "until Ctrl+C"
    )
    print(f"Watching foreground app switches {mode}...", flush=True)

    with ForegroundAppListener(on_activate=_on_activate):
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    step = min(_WATCH_POLL_INTERVAL_SEC, remaining)
                else:
                    step = _WATCH_POLL_INTERVAL_SEC
                run_loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(step))
        except KeyboardInterrupt:
            pass

    print("Stopped watching foreground app switches.", flush=True)
    return 0


def _run_enforcer_cli(allow_bundle_ids: Sequence[str], duration_sec: float) -> int:
    from Foundation import NSDate, NSRunLoop

    rules = [
        AllowlistRuleInput(
            target_type=classify_app_target_type(bundle_id),
            target_value=bundle_id,
            display_name=bundle_id,
        )
        for bundle_id in dict.fromkeys(b.strip() for b in allow_bundle_ids if b.strip())
    ]
    if not rules:
        print("No valid bundle IDs supplied for --enforce.", flush=True)
        return 2

    def _on_enforcement(result: AppEnforcementResult) -> None:
        latency = f"{result.latency_ms:.1f}ms" if result.latency_ms is not None else "-"
        print(
            f"{result.decision.value} | {result.app.bundle_id} | "
            f"hidden={result.hidden_ok} snap_back={result.snap_back_bundle_id} "
            f"latency={latency}",
            flush=True,
        )

    run_loop = NSRunLoop.currentRunLoop()
    deadline = time.monotonic() + duration_sec if duration_sec > 0 else None
    mode = f"for {duration_sec:.1f}s" if duration_sec > 0 else "until Ctrl+C"
    with tempfile.TemporaryDirectory(prefix="lockin-enforce-") as tmp_dir:
        db = Database(Path(tmp_dir) / "focus.db")
        db.initialize()
        controller = SessionController(db)
        session, _ = controller.start_session(
            duration_sec=max(60, int(duration_sec) if duration_sec > 0 else 3600),
            rules=rules,
        )
        print(f"Enforcing allowlist ({len(rules)} apps/PWAs) {mode}...", flush=True)
        enforcer = AppEnforcer(controller, on_enforcement=_on_enforcement)
        with enforcer:
            enforcer.start(session.session_id)
            try:
                while True:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        step = min(_WATCH_POLL_INTERVAL_SEC, remaining)
                    else:
                        step = _WATCH_POLL_INTERVAL_SEC
                    run_loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(step))
            except KeyboardInterrupt:
                pass
        controller.end_session(session.session_id, SessionStatus.COMPLETED)
        blocked_count = sum(
            1
            for event in controller.list_session_events(session.session_id)
            if event.event_type == EventType.BLOCKED_APP
        )
        print(f"Stopped enforcement. BLOCKED_APP events logged: {blocked_count}", flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Discover running macOS apps/Chrome PWAs or watch/enforce foreground switches."
    )
    parser.add_argument(
        "--watch",
        nargs="?",
        const=0.0,
        default=None,
        type=float,
        metavar="SECONDS",
        help="Watch foreground app switches for SECONDS (0 or omitted = until Ctrl+C).",
    )
    parser.add_argument(
        "--enforce",
        action="store_true",
        help="Opt-in live enforcement using a temporary SQLite DB (hides unallowed apps).",
    )
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="BUNDLE_ID",
        help="Allowed bundle ID for --enforce (repeatable).",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="Duration for --enforce (0 = until Ctrl+C).",
    )
    args = parser.parse_args(argv)

    if args.enforce and args.watch is not None:
        parser.error("--enforce cannot be combined with --watch.")
    if args.enforce:
        if not args.allow:
            parser.error("--enforce requires at least one --allow BUNDLE_ID.")
        if args.seconds < 0:
            parser.error("--seconds must be >= 0.")
        return _run_enforcer_cli(args.allow, args.seconds)

    if args.watch is not None:
        if args.watch < 0:
            parser.error("--watch SECONDS must be >= 0.")
        return _watch_foreground_apps(args.watch)

    apps = discover_running_apps()
    print(format_running_apps(apps))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
