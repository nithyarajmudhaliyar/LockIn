"""Unit tests for running app and Chrome PWA discovery (M2.2)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lockin.app_enforcer import (
    AppActivationEvent,
    AppEnforcer,
    AppEnforcementResult,
    AppFocusGuard,
    CHROME_PWA_BUNDLE_PREFIX,
    EnforcementDecision,
    ForegroundAppListener,
    RunningAppInfo,
    classify_app_target_type,
    derive_allowed_bundle_ids,
    discover_running_apps,
    format_activation_event,
    format_running_apps,
    running_app_from_ns_app,
)
from lockin.controller import AllowlistRuleInput, SessionController
from lockin.models import (
    AllowlistRule,
    ConflictError,
    EmergencyPass,
    EventType,
    NotFoundError,
    PassStatus,
    RuleTargetType,
    SessionStatus,
    ValidationError,
)
from lockin.permissions import CHROME_BUNDLE_ID
from lockin.storage import Database

_POLICY_REGULAR = 0
_POLICY_ACCESSORY = 1
_POLICY_PROHIBITED = 2


@dataclass
class _FakeRunningApp:
    bundle_id: str | None
    name: str | None
    pid: int
    policy: int = _POLICY_REGULAR
    terminated: bool = False
    active: bool = False

    def bundleIdentifier(self) -> str | None:
        return self.bundle_id

    def localizedName(self) -> str | None:
        return self.name

    def processIdentifier(self) -> int:
        return self.pid

    def activationPolicy(self) -> int:
        return self.policy

    def isTerminated(self) -> bool:
        return self.terminated

    def isActive(self) -> bool:
        return self.active


def test_classify_app_target_type() -> None:
    assert classify_app_target_type("com.microsoft.VSCode") == RuleTargetType.APP
    assert (
        classify_app_target_type(f"{CHROME_PWA_BUNDLE_PREFIX}abcdef12345")
        == RuleTargetType.PWA
    )


def test_discover_filters_non_regular_terminated_and_blank_bundle_ids() -> None:
    stubs = [
        _FakeRunningApp("com.microsoft.VSCode", "VS Code", 100, policy=_POLICY_REGULAR),
        _FakeRunningApp("com.apple.controlcenter", "Control Center", 101, policy=_POLICY_ACCESSORY),
        _FakeRunningApp("com.apple.dock.extra", "Dock Extra", 102, policy=_POLICY_PROHIBITED),
        _FakeRunningApp("com.slack.Slack", "Slack", 103, terminated=True),
        _FakeRunningApp(None, "Nameless", 104),
        _FakeRunningApp("   ", "Blank ID", 105),
    ]

    result = discover_running_apps(
        running_apps_provider=lambda: stubs,
        regular_activation_policy=_POLICY_REGULAR,
    )

    assert [app.bundle_id for app in result] == ["com.microsoft.VSCode"]


def test_discover_classifies_pwas_and_falls_back_to_bundle_id() -> None:
    pwa_id = f"{CHROME_PWA_BUNDLE_PREFIX}gmailshim"
    stubs = [
        _FakeRunningApp(pwa_id, "Gmail", 200),
        _FakeRunningApp("com.example.NoName", None, 201),
        _FakeRunningApp("com.example.BlankName", "   ", 202),
    ]

    result = discover_running_apps(
        running_apps_provider=lambda: stubs,
        regular_activation_policy=_POLICY_REGULAR,
    )

    by_id = {app.bundle_id: app for app in result}
    assert by_id[pwa_id].target_type == RuleTargetType.PWA
    assert by_id[pwa_id].display_name == "Gmail"
    assert by_id["com.example.NoName"].target_type == RuleTargetType.APP
    assert by_id["com.example.NoName"].display_name == "com.example.NoName"
    assert by_id["com.example.BlankName"].display_name == "com.example.BlankName"


def test_discover_deduplicates_preferring_active_then_lowest_pid() -> None:
    stubs = [
        _FakeRunningApp("com.google.Chrome", "Chrome", 500, active=False),
        _FakeRunningApp("com.google.Chrome", "Chrome", 900, active=True),
        _FakeRunningApp("com.microsoft.VSCode", "VS Code", 300, active=False),
        _FakeRunningApp("com.microsoft.VSCode", "VS Code", 250, active=False),
        _FakeRunningApp("com.apple.Terminal", "Terminal", 410, active=True),
        _FakeRunningApp("com.apple.Terminal", "Terminal", 390, active=True),
    ]

    result = discover_running_apps(
        running_apps_provider=lambda: stubs,
        regular_activation_policy=_POLICY_REGULAR,
    )

    by_id = {app.bundle_id: app for app in result}
    assert by_id["com.google.Chrome"].pid == 900
    assert by_id["com.google.Chrome"].is_active is True
    assert by_id["com.microsoft.VSCode"].pid == 250
    assert by_id["com.apple.Terminal"].pid == 390


def test_discover_excludes_bundle_ids_and_sorts_case_insensitively() -> None:
    stubs = [
        _FakeRunningApp("com.zeta.App", "zoom", 1),
        _FakeRunningApp("com.apple.Finder", "Finder", 2),
        _FakeRunningApp("com.alpha.App", "alpha", 3),
        _FakeRunningApp("com.excluded.App", "AAA Excluded", 4),
        _FakeRunningApp("com.beta.One", "Beta", 5),
        _FakeRunningApp("com.beta.Two", "beta", 6),
    ]

    result = discover_running_apps(
        running_apps_provider=lambda: stubs,
        regular_activation_policy=_POLICY_REGULAR,
        exclude_bundle_ids={"com.excluded.App"},
    )

    assert [app.bundle_id for app in result] == [
        "com.alpha.App",
        "com.beta.One",
        "com.beta.Two",
        "com.apple.Finder",
        "com.zeta.App",
    ]


def test_running_app_info_to_rule_input() -> None:
    app = RunningAppInfo(
        bundle_id=f"{CHROME_PWA_BUNDLE_PREFIX}mail",
        display_name="Gmail",
        pid=42,
        target_type=RuleTargetType.PWA,
        is_active=True,
    )
    assert app.to_rule_input() == AllowlistRuleInput(
        target_type=RuleTargetType.PWA,
        target_value=f"{CHROME_PWA_BUNDLE_PREFIX}mail",
        display_name="Gmail",
    )


def test_format_running_apps_groups_and_marks_active() -> None:
    output = format_running_apps(
        [
            RunningAppInfo(
                bundle_id="com.microsoft.VSCode",
                display_name="VS Code",
                pid=10,
                target_type=RuleTargetType.APP,
                is_active=True,
            ),
            RunningAppInfo(
                bundle_id=f"{CHROME_PWA_BUNDLE_PREFIX}mail",
                display_name="Gmail",
                pid=20,
                target_type=RuleTargetType.PWA,
                is_active=False,
            ),
        ]
    )
    assert "Apps (1):" in output
    assert "VS Code (com.microsoft.VSCode) [APP] [active]" in output
    assert "Chrome PWAs (1):" in output
    assert f"Gmail ({CHROME_PWA_BUNDLE_PREFIX}mail) [PWA]" in output
    assert "[active]" not in output.split("Chrome PWAs (1):")[1]


_FAKE_NOTIFICATION_NAME = "NSWorkspaceDidActivateApplicationNotification"
_FAKE_APP_KEY = "NSWorkspaceApplicationKey"


class _FakeNotification:
    def __init__(self, user_info: dict[str, object] | None) -> None:
        self._user_info = user_info

    def userInfo(self) -> dict[str, object] | None:
        return self._user_info


class _FakeNotificationCenter:
    def __init__(self) -> None:
        self.observers: list[tuple[str, object, Callable[[object], None]]] = []
        self.removed: list[object] = []
        self._next_token = 1

    def addObserverForName_object_queue_usingBlock_(
        self,
        name: str,
        obj: object,
        queue: object,
        block: Callable[[object], None],
    ) -> object:
        assert obj is None
        assert queue is None
        token = f"observer-{self._next_token}"
        self._next_token += 1
        self.observers.append((name, token, block))
        return token

    def removeObserver_(self, token: object) -> None:
        self.removed.append(token)
        self.observers = [
            entry for entry in self.observers if entry[1] != token
        ]

    def emit(self, notification: object) -> None:
        for _name, _token, block in list(self.observers):
            block(notification)


def _utc(hour: int = 10, minute: int = 0) -> datetime:
    return datetime(2026, 12, 30, hour, minute, tzinfo=timezone.utc)


def test_running_app_from_ns_app_and_event_validation() -> None:
    assert running_app_from_ns_app(None, regular_activation_policy=_POLICY_REGULAR) is None
    assert (
        running_app_from_ns_app(
            _FakeRunningApp("com.apple.controlcenter", "CC", 1, policy=_POLICY_ACCESSORY),
            regular_activation_policy=_POLICY_REGULAR,
        )
        is None
    )
    assert (
        running_app_from_ns_app(
            _FakeRunningApp("com.slack.Slack", "Slack", 2, terminated=True),
            regular_activation_policy=_POLICY_REGULAR,
        )
        is None
    )
    assert (
        running_app_from_ns_app(
            _FakeRunningApp("   ", "Blank", 3),
            regular_activation_policy=_POLICY_REGULAR,
        )
        is None
    )

    info = running_app_from_ns_app(
        _FakeRunningApp("com.example.App", None, 4, active=True),
        regular_activation_policy=_POLICY_REGULAR,
    )
    assert info == RunningAppInfo(
        bundle_id="com.example.App",
        display_name="com.example.App",
        pid=4,
        target_type=RuleTargetType.APP,
        is_active=True,
    )

    with pytest.raises(ValidationError):
        AppActivationEvent(app=info, occurred_at=datetime(2026, 12, 30, 10, 0))
    ist = timezone(timedelta(hours=5, minutes=30))
    with pytest.raises(ValidationError):
        AppActivationEvent(
            app=info, occurred_at=datetime(2026, 12, 30, 10, 0, tzinfo=ist)
        )


def test_listener_start_stop_idempotent_and_context_manager() -> None:
    center = _FakeNotificationCenter()
    listener = ForegroundAppListener(
        on_activate=lambda _event: None,
        notification_center_provider=lambda: center,
        notification_name=_FAKE_NOTIFICATION_NAME,
        app_user_info_key=_FAKE_APP_KEY,
        regular_activation_policy=_POLICY_REGULAR,
    )

    assert not listener.is_running
    # Safe to stop before starting.
    listener.stop()
    assert center.removed == []

    listener.start()
    listener.start()
    assert listener.is_running
    assert len(center.observers) == 1
    assert center.observers[0][0] == _FAKE_NOTIFICATION_NAME

    listener.stop()
    listener.stop()
    assert not listener.is_running
    assert len(center.observers) == 0
    assert center.removed == ["observer-1"]

    with pytest.raises(RuntimeError, match="boom"):
        with listener:
            assert listener.is_running
            assert len(center.observers) == 1
            raise RuntimeError("boom")
    assert not listener.is_running
    assert len(center.observers) == 0
    assert center.removed == ["observer-1", "observer-2"]


def test_listener_emits_events_for_regular_app_and_chrome_pwa() -> None:
    center = _FakeNotificationCenter()
    received: list[AppActivationEvent] = []
    timestamp = _utc(11, 15)
    pwa_id = f"{CHROME_PWA_BUNDLE_PREFIX}gmailshim"

    listener = ForegroundAppListener(
        on_activate=received.append,
        notification_center_provider=lambda: center,
        notification_name=_FAKE_NOTIFICATION_NAME,
        app_user_info_key=_FAKE_APP_KEY,
        regular_activation_policy=_POLICY_REGULAR,
        clock=lambda: timestamp,
    )

    with listener:
        center.emit(
            _FakeNotification(
                {_FAKE_APP_KEY: _FakeRunningApp("com.microsoft.VSCode", "VS Code", 10, active=True)}
            )
        )
        center.emit(
            _FakeNotification(
                {_FAKE_APP_KEY: _FakeRunningApp(pwa_id, "Gmail", 20, active=True)}
            )
        )

    assert len(received) == 2
    assert received[0].app.bundle_id == "com.microsoft.VSCode"
    assert received[0].app.target_type == RuleTargetType.APP
    assert received[0].occurred_at == timestamp
    assert received[1].app.bundle_id == pwa_id
    assert received[1].app.target_type == RuleTargetType.PWA
    assert received[1].occurred_at == timestamp

    formatted = format_activation_event(received[1])
    assert "Gmail" in formatted
    assert pwa_id in formatted
    assert "[PWA]" in formatted


def test_listener_ignores_invalid_background_terminated_and_excluded_notifications() -> None:
    center = _FakeNotificationCenter()
    received: list[AppActivationEvent] = []

    listener = ForegroundAppListener(
        on_activate=received.append,
        notification_center_provider=lambda: center,
        notification_name=_FAKE_NOTIFICATION_NAME,
        app_user_info_key=_FAKE_APP_KEY,
        regular_activation_policy=_POLICY_REGULAR,
        clock=lambda: _utc(11, 20),
        exclude_bundle_ids={"com.excluded.LockIn"},
    )

    with listener:
        center.emit(None)
        center.emit(_FakeNotification(None))
        center.emit(_FakeNotification({}))
        center.emit(_FakeNotification({"otherKey": _FakeRunningApp("com.microsoft.VSCode", "VS Code", 1)}))
        center.emit(_FakeNotification({_FAKE_APP_KEY: None}))
        center.emit(
            _FakeNotification(
                {_FAKE_APP_KEY: _FakeRunningApp("com.apple.controlcenter", "CC", 2, policy=_POLICY_ACCESSORY)}
            )
        )
        center.emit(
            _FakeNotification(
                {_FAKE_APP_KEY: _FakeRunningApp("com.slack.Slack", "Slack", 3, terminated=True)}
            )
        )
        center.emit(
            _FakeNotification(
                {_FAKE_APP_KEY: _FakeRunningApp("   ", "Blank", 4)}
            )
        )
        center.emit(
            _FakeNotification(
                {_FAKE_APP_KEY: _FakeRunningApp("com.excluded.LockIn", "LockIn", 5)}
            )
        )

    assert received == []


class _ControllableFakeApp(_FakeRunningApp):
    def __init__(
        self,
        bundle_id: str,
        name: str,
        pid: int,
        *,
        policy: int = _POLICY_REGULAR,
        terminated: bool = False,
        active: bool = False,
        hide_result: bool = True,
        hide_error: Exception | None = None,
        activate_result: bool = True,
        activate_error: Exception | None = None,
    ) -> None:
        super().__init__(
            bundle_id=bundle_id,
            name=name,
            pid=pid,
            policy=policy,
            terminated=terminated,
            active=active,
        )
        self.hide_result = hide_result
        self.hide_error = hide_error
        self.activate_result = activate_result
        self.activate_error = activate_error
        self.hide_calls = 0
        self.activate_calls: list[int] = []
        self.terminate_calls = 0
        self.force_terminate_calls = 0

    def hide(self) -> bool:
        self.hide_calls += 1
        if self.hide_error is not None:
            raise self.hide_error
        return self.hide_result

    def activateWithOptions_(self, options: int) -> bool:
        self.activate_calls.append(options)
        if self.activate_error is not None:
            raise self.activate_error
        return self.activate_result

    def terminate(self) -> bool:
        self.terminate_calls += 1
        raise AssertionError("terminate() must never be called by LockIn")

    def forceTerminate(self) -> bool:
        self.force_terminate_calls += 1
        raise AssertionError("forceTerminate() must never be called by LockIn")


class _FakeMonotonicClock:
    def __init__(self, values: list[float]) -> None:
        self._values = list(values)
        self._index = 0

    def __call__(self) -> float:
        value = self._values[min(self._index, len(self._values) - 1)]
        self._index += 1
        return value


def _event_for(app: _ControllableFakeApp, minute: int = 30) -> AppActivationEvent:
    info = running_app_from_ns_app(app, regular_activation_policy=_POLICY_REGULAR)
    assert info is not None
    return AppActivationEvent(app=info, occurred_at=_utc(12, minute))


def test_focus_guard_rejects_empty_allowed_bundle_ids() -> None:
    with pytest.raises(ValidationError):
        AppFocusGuard([], regular_activation_policy=_POLICY_REGULAR, activate_options=2)
    with pytest.raises(ValidationError):
        AppFocusGuard(["   ", ""], regular_activation_policy=_POLICY_REGULAR, activate_options=2)

    guard = AppFocusGuard(
        ["  com.microsoft.VSCode  "],
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
    )
    assert guard.allowed_bundle_ids == frozenset({"com.microsoft.VSCode"})

    with pytest.raises(ValidationError):
        guard.update_allowed_bundle_ids(["   "])
    assert guard.allowed_bundle_ids == frozenset({"com.microsoft.VSCode"})


def test_focus_guard_allows_and_ignores_self() -> None:
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 10)
    lockin = _ControllableFakeApp("com.lockin.app", "LockIn", 20)
    guard = AppFocusGuard(
        ["com.microsoft.VSCode"],
        self_bundle_ids=["com.lockin.app"],
        running_apps_provider=lambda: [vscode, lockin],
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
    )

    allowed_res = guard.enforce_event(_event_for(vscode, 1))
    assert allowed_res.decision == EnforcementDecision.ALLOWED
    assert allowed_res.hidden_ok is False
    assert guard.last_allowed_bundle_id == "com.microsoft.VSCode"
    assert vscode.hide_calls == 0

    self_res = guard.enforce_event(_event_for(lockin, 2))
    assert self_res.decision == EnforcementDecision.IGNORED
    assert self_res.hidden_ok is False
    assert guard.last_allowed_bundle_id == "com.microsoft.VSCode"
    assert lockin.hide_calls == 0


def test_focus_guard_hides_unallowed_app_and_pwa_without_terminating() -> None:
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 10)
    notes = _ControllableFakeApp("com.apple.Notes", "Notes", 11)
    slack = _ControllableFakeApp("com.tinyspeck.slackmacgap", "Slack", 20)
    pwa_id = f"{CHROME_PWA_BUNDLE_PREFIX}social"
    social_pwa = _ControllableFakeApp(pwa_id, "Social", 30)
    clock = _FakeMonotonicClock([10.0, 10.0125, 20.0, 20.008])

    guard = AppFocusGuard(
        ["com.microsoft.VSCode", "com.apple.Notes"],
        running_apps_provider=lambda: [notes, vscode, slack, social_pwa],
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
        monotonic_clock=clock,
    )

    # Record VS Code as last allowed app (even though Notes sorts earlier alphabetically).
    guard.enforce_event(_event_for(vscode, 0))

    res_app = guard.enforce_event(_event_for(slack, 1))
    assert res_app.decision == EnforcementDecision.HIDDEN
    assert res_app.hidden_ok is True
    assert res_app.snap_back_bundle_id == "com.microsoft.VSCode"
    assert res_app.snap_back_ok is True
    assert res_app.latency_ms == pytest.approx(12.5)
    assert slack.hide_calls == 1
    assert slack.terminate_calls == 0
    assert slack.force_terminate_calls == 0
    assert vscode.activate_calls == [2]

    res_pwa = guard.enforce_event(_event_for(social_pwa, 2))
    assert res_pwa.decision == EnforcementDecision.HIDDEN
    assert res_pwa.hidden_ok is True
    assert res_pwa.snap_back_bundle_id == "com.microsoft.VSCode"
    assert res_pwa.snap_back_ok is True
    assert res_pwa.latency_ms == pytest.approx(8.0)
    assert social_pwa.hide_calls == 1
    assert social_pwa.terminate_calls == 0
    assert social_pwa.force_terminate_calls == 0
    assert vscode.activate_calls == [2, 2]


def test_focus_guard_snap_back_fallback_and_no_allowed_running() -> None:
    alpha = _ControllableFakeApp("com.example.Alpha", "alpha", 10)
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 11)
    slack = _ControllableFakeApp("com.tinyspeck.slackmacgap", "Slack", 20)
    running: list[_ControllableFakeApp] = [vscode, alpha, slack]

    guard = AppFocusGuard(
        ["com.microsoft.VSCode", "com.example.Alpha"],
        running_apps_provider=lambda: running,
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
    )

    # No last_allowed_bundle_id yet -> deterministic alphabetical fallback picks Alpha.
    first_hide = guard.enforce_event(_event_for(slack, 1))
    assert first_hide.snap_back_bundle_id == "com.example.Alpha"
    assert first_hide.snap_back_ok is True
    assert alpha.activate_calls == [2]

    # Set VS Code as last allowed, then simulate VS Code quitting -> falls back to Alpha.
    guard.enforce_event(_event_for(vscode, 2))
    running = [alpha, slack]
    second_hide = guard.enforce_event(_event_for(slack, 3))
    assert second_hide.snap_back_bundle_id == "com.example.Alpha"
    assert second_hide.snap_back_ok is True
    assert alpha.activate_calls == [2, 2]

    # Zero allowed apps running -> still hides Slack cleanly with no snap-back target.
    running = [slack]
    third_hide = guard.enforce_event(_event_for(slack, 4))
    assert third_hide.decision == EnforcementDecision.HIDDEN
    assert third_hide.hidden_ok is True
    assert third_hide.snap_back_bundle_id is None
    assert third_hide.snap_back_ok is False


def test_focus_guard_dynamic_allowlist_update() -> None:
    pwa_id = f"{CHROME_PWA_BUNDLE_PREFIX}gmail"
    gmail_pwa = _ControllableFakeApp(pwa_id, "Gmail", 10)
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 11)
    notes = _ControllableFakeApp("com.apple.Notes", "Notes", 12)

    guard = AppFocusGuard(
        ["com.microsoft.VSCode", "com.apple.Notes"],
        running_apps_provider=lambda: [gmail_pwa, vscode, notes],
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
    )

    guard.enforce_event(_event_for(vscode, 0))
    assert guard.last_allowed_bundle_id == "com.microsoft.VSCode"

    # Emergency pass allows Gmail PWA and removes VS Code.
    guard.update_allowed_bundle_ids([pwa_id, "com.apple.Notes"])
    assert guard.last_allowed_bundle_id is None

    pwa_res = guard.enforce_event(_event_for(gmail_pwa, 1))
    assert pwa_res.decision == EnforcementDecision.ALLOWED
    assert gmail_pwa.hide_calls == 0

    vscode_res = guard.enforce_event(_event_for(vscode, 2))
    assert vscode_res.decision == EnforcementDecision.HIDDEN
    assert vscode_res.hidden_ok is True
    assert vscode_res.snap_back_bundle_id == pwa_id


def test_focus_guard_handles_hide_activate_and_provider_errors() -> None:
    vscode = _ControllableFakeApp(
        "com.microsoft.VSCode",
        "VS Code",
        10,
        activate_error=RuntimeError("activate failed"),
    )
    slack = _ControllableFakeApp(
        "com.tinyspeck.slackmacgap",
        "Slack",
        20,
        hide_error=RuntimeError("hide failed"),
    )
    guard = AppFocusGuard(
        ["com.microsoft.VSCode"],
        running_apps_provider=lambda: [vscode, slack],
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
    )
    res = guard.enforce_event(_event_for(slack, 1))
    assert res.decision == EnforcementDecision.HIDDEN
    assert res.hidden_ok is False
    assert res.snap_back_bundle_id == "com.microsoft.VSCode"
    assert res.snap_back_ok is False
    assert res.latency_ms is not None and res.latency_ms >= 0.0

    def _broken_provider() -> list[object]:
        raise RuntimeError("workspace unavailable")

    direct_slack = _ControllableFakeApp("com.tinyspeck.slackmacgap", "Slack", 21)
    guard_broken = AppFocusGuard(
        ["com.microsoft.VSCode"],
        running_apps_provider=_broken_provider,
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
    )
    res_direct = guard_broken.enforce_event(_event_for(direct_slack, 2), ns_app=direct_slack)
    assert res_direct.decision == EnforcementDecision.HIDDEN
    assert res_direct.hidden_ok is True
    assert res_direct.snap_back_bundle_id is None
    assert res_direct.snap_back_ok is False


def _new_controller(tmp_path: Path) -> SessionController:
    db = Database(tmp_path / "focus.db")
    db.initialize()
    return SessionController(db, clock=lambda: _utc(13, 0))


def test_derive_allowed_bundle_ids_rules_and_passes() -> None:
    app_rule = AllowlistRule("r1", "s1", RuleTargetType.APP, "com.microsoft.VSCode", "VS Code")
    pwa_rule = AllowlistRule(
        "r2", "s1", RuleTargetType.PWA, f"{CHROME_PWA_BUNDLE_PREFIX}docs", "Docs"
    )
    domain_rule = AllowlistRule("r3", "s1", RuleTargetType.DOMAIN, "leetcode.com", "LeetCode")
    tab_rule = AllowlistRule("r4", "s1", RuleTargetType.TAB_URL, "https://github.com", "GitHub")

    assert derive_allowed_bundle_ids([app_rule, pwa_rule]) == {
        "com.microsoft.VSCode",
        f"{CHROME_PWA_BUNDLE_PREFIX}docs",
    }
    assert derive_allowed_bundle_ids([app_rule, domain_rule]) == {
        "com.microsoft.VSCode",
        CHROME_BUNDLE_ID,
    }
    assert derive_allowed_bundle_ids([tab_rule]) == {CHROME_BUNDLE_ID}

    active_bundle_pass = EmergencyPass(
        pass_id="p1",
        session_id="s1",
        request_id="req-1",
        started_at=_utc(13, 0),
        expires_at=_utc(13, 5),
        status=PassStatus.ACTIVE,
        target_bundle_id=f"{CHROME_PWA_BUNDLE_PREFIX}gmail",
    )
    extended_domain_pass = EmergencyPass(
        pass_id="p2",
        session_id="s1",
        request_id="req-2",
        started_at=_utc(13, 0),
        expires_at=_utc(13, 10),
        status=PassStatus.EXTENDED,
        target_domain="mail.google.com",
    )
    expired_pass = EmergencyPass(
        pass_id="p3",
        session_id="s1",
        request_id="req-3",
        started_at=_utc(13, 0),
        expires_at=_utc(13, 5),
        status=PassStatus.EXPIRED,
        target_domain="calendar.google.com",
        target_bundle_id=f"{CHROME_PWA_BUNDLE_PREFIX}calendar",
    )

    assert derive_allowed_bundle_ids([app_rule], active_bundle_pass) == {
        "com.microsoft.VSCode",
        f"{CHROME_PWA_BUNDLE_PREFIX}gmail",
    }
    assert derive_allowed_bundle_ids([app_rule], extended_domain_pass) == {
        "com.microsoft.VSCode",
        CHROME_BUNDLE_ID,
    }
    assert derive_allowed_bundle_ids([app_rule], expired_pass) == {
        "com.microsoft.VSCode",
    }


def test_app_enforcer_end_to_end_logging_and_snap_back(tmp_path: Path) -> None:
    controller = _new_controller(tmp_path)
    session, _ = controller.start_session(
        3600,
        [AllowlistRuleInput(RuleTargetType.APP, "com.microsoft.VSCode", "VS Code")],
    )
    center = _FakeNotificationCenter()
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 10)
    slack = _ControllableFakeApp("com.tinyspeck.slackmacgap", "Slack", 20)
    pwa_id = f"{CHROME_PWA_BUNDLE_PREFIX}social"
    social_pwa = _ControllableFakeApp(pwa_id, "Social", 30)
    lockin = _ControllableFakeApp("com.lockin.app", "LockIn", 40)
    results: list[AppEnforcementResult] = []

    enforcer = AppEnforcer(
        controller,
        self_bundle_ids={"com.lockin.app"},
        on_enforcement=results.append,
        running_apps_provider=lambda: [vscode, slack, social_pwa, lockin],
        notification_center_provider=lambda: center,
        notification_name=_FAKE_NOTIFICATION_NAME,
        app_user_info_key=_FAKE_APP_KEY,
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
        clock=lambda: _utc(13, 1),
    )

    with enforcer:
        enforcer.start(session.session_id)
        for app in (vscode, slack, social_pwa, lockin):
            center.emit(_FakeNotification({_FAKE_APP_KEY: app}))

    assert [r.decision for r in results] == [
        EnforcementDecision.ALLOWED,
        EnforcementDecision.HIDDEN,
        EnforcementDecision.HIDDEN,
        EnforcementDecision.IGNORED,
    ]
    assert slack.hide_calls == 1
    assert slack.terminate_calls == 0
    assert slack.force_terminate_calls == 0
    assert social_pwa.hide_calls == 1
    assert social_pwa.terminate_calls == 0
    assert social_pwa.force_terminate_calls == 0
    assert vscode.activate_calls == [2, 2]
    assert lockin.hide_calls == 0

    events = controller.list_session_events(session.session_id)
    assert [(e.event_type, e.target_label) for e in events] == [
        (EventType.BLOCKED_APP, "com.tinyspeck.slackmacgap"),
        (EventType.BLOCKED_APP, pwa_id),
    ]


def test_app_enforcer_dynamic_pass_refresh(tmp_path: Path) -> None:
    controller = _new_controller(tmp_path)
    pwa_id = f"{CHROME_PWA_BUNDLE_PREFIX}gmail"
    session, _ = controller.start_session(
        3600,
        [AllowlistRuleInput(RuleTargetType.APP, "com.microsoft.VSCode", "VS Code")],
    )
    center = _FakeNotificationCenter()
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 10)
    gmail_pwa = _ControllableFakeApp(pwa_id, "Gmail", 20)
    results: list[AppEnforcementResult] = []

    enforcer = AppEnforcer(
        controller,
        on_enforcement=results.append,
        running_apps_provider=lambda: [vscode, gmail_pwa],
        notification_center_provider=lambda: center,
        notification_name=_FAKE_NOTIFICATION_NAME,
        app_user_info_key=_FAKE_APP_KEY,
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
        clock=lambda: _utc(13, 2),
    )

    with enforcer:
        enforcer.start(session.session_id)
        active_pass = controller.activate_emergency_pass(
            session.session_id,
            request_id="req-gmail",
            target_bundle_id=pwa_id,
        ).emergency_pass

        updated = enforcer.refresh_allowlist()
        assert pwa_id in updated

        center.emit(_FakeNotification({_FAKE_APP_KEY: gmail_pwa}))
        assert results[-1].decision == EnforcementDecision.ALLOWED
        assert gmail_pwa.hide_calls == 0

        controller.expire_emergency_pass(active_pass.pass_id)
        after_expiry = enforcer.refresh_allowlist()
        assert pwa_id not in after_expiry

        center.emit(_FakeNotification({_FAKE_APP_KEY: gmail_pwa}))
        assert results[-1].decision == EnforcementDecision.HIDDEN
        assert gmail_pwa.hide_calls == 1

    blocked = [
        e
        for e in controller.list_session_events(session.session_id)
        if e.event_type == EventType.BLOCKED_APP
    ]
    assert [e.target_label for e in blocked] == [pwa_id]


def test_app_enforcer_lifecycle_idempotency_and_midflight_deletion(tmp_path: Path) -> None:
    controller = _new_controller(tmp_path)
    rules = [AllowlistRuleInput(RuleTargetType.APP, "com.microsoft.VSCode", "VS Code")]
    session1, _ = controller.start_session(3600, rules)
    center = _FakeNotificationCenter()
    vscode = _ControllableFakeApp("com.microsoft.VSCode", "VS Code", 10)
    slack = _ControllableFakeApp("com.tinyspeck.slackmacgap", "Slack", 20)
    results: list[AppEnforcementResult] = []

    enforcer = AppEnforcer(
        controller,
        on_enforcement=results.append,
        running_apps_provider=lambda: [vscode, slack],
        notification_center_provider=lambda: center,
        notification_name=_FAKE_NOTIFICATION_NAME,
        app_user_info_key=_FAKE_APP_KEY,
        regular_activation_policy=_POLICY_REGULAR,
        activate_options=2,
        clock=lambda: _utc(13, 3),
    )

    with pytest.raises(ConflictError):
        enforcer.refresh_allowlist()
    with pytest.raises(NotFoundError):
        enforcer.start("missing-session")

    enforcer.start(session1.session_id)
    assert enforcer.is_running
    assert enforcer.session_id == session1.session_id
    # Double start on same session is idempotent.
    enforcer.start(session1.session_id)
    assert len(center.observers) == 1

    # Cannot start for a different session while running.
    with pytest.raises(ConflictError):
        enforcer.start("other-session")

    # Ending and deleting session mid-flight must not crash the activation handler.
    controller.end_session(session1.session_id, SessionStatus.COMPLETED)
    controller.delete_session(session1.session_id)
    center.emit(_FakeNotification({_FAKE_APP_KEY: slack}))
    assert results[-1].decision == EnforcementDecision.HIDDEN
    assert slack.hide_calls == 1

    # Cannot start for an already-completed or overridden session.
    enforcer.stop()
    enforcer.stop()
    assert not enforcer.is_running
    assert enforcer.session_id is None
    assert len(center.observers) == 0

    # Notifications after stop are ignored.
    center.emit(_FakeNotification({_FAKE_APP_KEY: slack}))
    assert slack.hide_calls == 1

    session2, _ = controller.start_session(1800, rules)
    controller.end_session(session2.session_id, SessionStatus.COMPLETED)
    with pytest.raises(ConflictError):
        enforcer.start(session2.session_id)

    session3, _ = controller.start_session(1800, rules)
    controller.end_session(
        session3.session_id,
        SessionStatus.OVERRIDDEN,
        override_reason="Urgent hotfix",
    )
    with pytest.raises(ConflictError):
        enforcer.start(session3.session_id)
