"""Unit tests for running app and Chrome PWA discovery (M2.2)."""

from __future__ import annotations

from dataclasses import dataclass

from lockin.app_enforcer import (
    CHROME_PWA_BUNDLE_PREFIX,
    RunningAppInfo,
    classify_app_target_type,
    discover_running_apps,
    format_running_apps,
)
from lockin.controller import AllowlistRuleInput
from lockin.models import RuleTargetType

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
