"""Unit tests for running app and Chrome PWA discovery (M2.2)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from lockin.app_enforcer import (
    AppActivationEvent,
    CHROME_PWA_BUNDLE_PREFIX,
    ForegroundAppListener,
    RunningAppInfo,
    classify_app_target_type,
    discover_running_apps,
    format_activation_event,
    format_running_apps,
    running_app_from_ns_app,
)
from lockin.controller import AllowlistRuleInput
from lockin.models import RuleTargetType, ValidationError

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
