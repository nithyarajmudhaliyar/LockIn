"""Unit tests for macOS permission checker with mocked probes (M2.1)."""

from __future__ import annotations

from collections.abc import Sequence
import subprocess

import pytest

from lockin.models import ValidationError
from lockin.permissions import (
    ACCESSIBILITY_SETTINGS_URL,
    AUTOMATION_SETTINGS_URL,
    PermissionChecker,
    PermissionCheckResult,
    PermissionReport,
    PermissionState,
    format_permission_report,
)


def _completed(
    cmd: Sequence[str],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=list(cmd),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def test_check_accessibility_states() -> None:
    granted = PermissionChecker(accessibility_probe=lambda: True).check_accessibility()
    assert granted.permission == "accessibility"
    assert granted.state == PermissionState.GRANTED
    assert granted.settings_url == ACCESSIBILITY_SETTINGS_URL

    denied = PermissionChecker(accessibility_probe=lambda: False).check_accessibility()
    assert denied.state == PermissionState.DENIED
    assert denied.settings_url == ACCESSIBILITY_SETTINGS_URL

    def _boom() -> bool:
        raise OSError("framework unavailable")

    unknown = PermissionChecker(accessibility_probe=_boom).check_accessibility()
    assert unknown.state == PermissionState.UNKNOWN
    assert "framework unavailable" in unknown.message


def test_check_chrome_automation_not_running_skips_osascript() -> None:
    calls: list[tuple[list[str], float]] = []

    def _runner(cmd: Sequence[str], timeout_sec: float) -> subprocess.CompletedProcess[str]:
        calls.append((list(cmd), timeout_sec))
        return _completed(cmd, returncode=0)

    result = PermissionChecker(
        chrome_running_probe=lambda: False,
        osascript_runner=_runner,
    ).check_chrome_automation()

    assert result.permission == "chrome_automation"
    assert result.state == PermissionState.UNKNOWN
    assert "Google Chrome" in result.message
    assert result.settings_url == AUTOMATION_SETTINGS_URL
    assert calls == []


def test_check_chrome_automation_running_probe_failure_skips_osascript() -> None:
    called = False

    def _bad_running_probe() -> bool:
        raise RuntimeError("workspace error")

    def _runner(cmd: Sequence[str], timeout_sec: float) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        return _completed(cmd, returncode=0)

    result = PermissionChecker(
        chrome_running_probe=_bad_running_probe,
        osascript_runner=_runner,
    ).check_chrome_automation()

    assert result.state == PermissionState.UNKNOWN
    assert "workspace error" in result.message
    assert not called


def test_check_chrome_automation_granted() -> None:
    recorded: list[tuple[list[str], float]] = []

    def _runner(cmd: Sequence[str], timeout_sec: float) -> subprocess.CompletedProcess[str]:
        recorded.append((list(cmd), timeout_sec))
        return _completed(cmd, returncode=0, stdout="1\n")

    result = PermissionChecker(
        chrome_running_probe=lambda: True,
        osascript_runner=_runner,
    ).check_chrome_automation()

    assert result.state == PermissionState.GRANTED
    assert recorded == [
        (['osascript', '-e', 'tell application "Google Chrome" to count of windows'], 2.0)
    ]


@pytest.mark.parametrize(
    "stderr",
    [
        "execution error: Google Chrome got an error: Not authorized to send Apple events to Google Chrome. (-1743)",
        "Not authorized to send Apple events to Google Chrome.",
    ],
)
def test_check_chrome_automation_denied(stderr: str) -> None:
    result = PermissionChecker(
        chrome_running_probe=lambda: True,
        osascript_runner=lambda cmd, _timeout: _completed(cmd, returncode=1, stderr=stderr),
    ).check_chrome_automation()

    assert result.state == PermissionState.DENIED
    assert result.settings_url == AUTOMATION_SETTINGS_URL


def test_check_chrome_automation_timeout_and_errors() -> None:
    def _timeout(cmd: Sequence[str], timeout_sec: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=list(cmd), timeout=timeout_sec)

    timed_out = PermissionChecker(
        chrome_running_probe=lambda: True,
        osascript_runner=_timeout,
    ).check_chrome_automation()
    assert timed_out.state == PermissionState.UNKNOWN
    assert "Timed out" in timed_out.message

    unexpected = PermissionChecker(
        chrome_running_probe=lambda: True,
        osascript_runner=lambda cmd, _timeout: _completed(
            cmd, returncode=1, stderr="Application can't be found.\nextra line"
        ),
    ).check_chrome_automation()
    assert unexpected.state == PermissionState.UNKNOWN
    assert "Application can't be found." in unexpected.message
    assert "extra line" not in unexpected.message

    def _missing_bin(cmd: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("osascript not found")

    runner_error = PermissionChecker(
        chrome_running_probe=lambda: True,
        osascript_runner=_missing_bin,
    ).check_chrome_automation()
    assert runner_error.state == PermissionState.UNKNOWN
    assert "osascript not found" in runner_error.message


def test_permission_report_properties_and_check_all() -> None:
    both_granted = PermissionChecker(
        accessibility_probe=lambda: True,
        chrome_running_probe=lambda: True,
        osascript_runner=lambda cmd, _t: _completed(cmd, returncode=0, stdout="0\n"),
    ).check_all()
    assert isinstance(both_granted, PermissionReport)
    assert both_granted.all_granted is True
    assert both_granted.missing == []

    one_missing = PermissionChecker(
        accessibility_probe=lambda: False,
        chrome_running_probe=lambda: True,
        osascript_runner=lambda cmd, _t: _completed(cmd, returncode=0, stdout="2\n"),
    ).check_all()
    assert one_missing.all_granted is False
    assert [r.permission for r in one_missing.missing] == ["accessibility"]

    both_missing = PermissionReport(
        accessibility=PermissionCheckResult(
            permission="accessibility",
            state=PermissionState.DENIED,
            message="denied",
            settings_url=ACCESSIBILITY_SETTINGS_URL,
        ),
        chrome_automation=PermissionCheckResult(
            permission="chrome_automation",
            state=PermissionState.UNKNOWN,
            message="closed",
            settings_url=AUTOMATION_SETTINGS_URL,
        ),
    )
    assert both_missing.all_granted is False
    assert [r.permission for r in both_missing.missing] == [
        "accessibility",
        "chrome_automation",
    ]


@pytest.mark.parametrize(
    "settings_url",
    [ACCESSIBILITY_SETTINGS_URL, AUTOMATION_SETTINGS_URL],
)
def test_open_settings_accepts_allowlisted_urls(settings_url: str) -> None:
    calls: list[list[str]] = []

    def _ok_runner(cmd: Sequence[str], _t: float) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return _completed(cmd, returncode=0)

    assert PermissionChecker(open_runner=_ok_runner).open_settings(settings_url) is True
    assert calls == [["open", settings_url]]

    failing = PermissionChecker(
        open_runner=lambda cmd, _t: _completed(cmd, returncode=1)
    )
    assert failing.open_settings(settings_url) is False

    def _raises(_cmd: Sequence[str], _t: float) -> subprocess.CompletedProcess[str]:
        raise OSError("open failed")

    assert PermissionChecker(open_runner=_raises).open_settings(settings_url) is False


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "https://example.com",
        "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera",
        123,
    ],
)
def test_open_settings_rejects_untrusted_urls(bad_url: object) -> None:
    called = False

    def _runner(cmd: Sequence[str], _t: float) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        return _completed(cmd, returncode=0)

    checker = PermissionChecker(open_runner=_runner)
    with pytest.raises(ValidationError):
        checker.open_settings(bad_url)  # type: ignore[arg-type]
    assert not called


def test_format_permission_report() -> None:
    report = PermissionChecker(
        accessibility_probe=lambda: False,
        chrome_running_probe=lambda: False,
    ).check_all()
    output = format_permission_report(report)
    assert "Accessibility: DENIED" in output
    assert ACCESSIBILITY_SETTINGS_URL in output
    assert "Chrome Automation: UNKNOWN" in output
    assert AUTOMATION_SETTINGS_URL in output
    assert "Overall: 2 missing" in output
