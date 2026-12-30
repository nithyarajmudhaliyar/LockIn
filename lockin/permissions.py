"""macOS Accessibility and Google Chrome Automation permission checks for LockIn."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ctypes
from dataclasses import dataclass
from enum import StrEnum
import subprocess
import sys

from lockin.models import ValidationError

ACCESSIBILITY_SETTINGS_URL = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
)
AUTOMATION_SETTINGS_URL = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"
)
_ALLOWED_SETTINGS_URLS = frozenset(
    {ACCESSIBILITY_SETTINGS_URL, AUTOMATION_SETTINGS_URL}
)

CHROME_BUNDLE_ID = "com.google.Chrome"
_APPLICATION_SERVICES_FRAMEWORK = (
    "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
)
_CHROME_WINDOW_COUNT_SCRIPT = 'tell application "Google Chrome" to count of windows'
_DEFAULT_OSASCRIPT_TIMEOUT_SEC = 2.0
_OPEN_SETTINGS_TIMEOUT_SEC = 5.0

AccessibilityProbe = Callable[[], bool]
ChromeRunningProbe = Callable[[], bool]
CommandRunner = Callable[[Sequence[str], float], subprocess.CompletedProcess[str]]


class PermissionState(StrEnum):
    GRANTED = "GRANTED"
    DENIED = "DENIED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class PermissionCheckResult:
    """Result of checking one required macOS privacy permission."""

    permission: str
    state: PermissionState
    message: str
    settings_url: str


@dataclass(frozen=True)
class PermissionReport:
    """Combined status for all permissions required by LockIn v1."""

    accessibility: PermissionCheckResult
    chrome_automation: PermissionCheckResult

    @property
    def all_granted(self) -> bool:
        return (
            self.accessibility.state == PermissionState.GRANTED
            and self.chrome_automation.state == PermissionState.GRANTED
        )

    @property
    def missing(self) -> list[PermissionCheckResult]:
        return [
            result
            for result in (self.accessibility, self.chrome_automation)
            if result.state != PermissionState.GRANTED
        ]


def _default_accessibility_probe() -> bool:
    if sys.platform != "darwin":
        raise OSError("Accessibility check is only supported on macOS.")
    app_services = ctypes.CDLL(_APPLICATION_SERVICES_FRAMEWORK)
    ax_is_process_trusted = app_services.AXIsProcessTrusted
    ax_is_process_trusted.argtypes = []
    ax_is_process_trusted.restype = ctypes.c_bool
    return bool(ax_is_process_trusted())


def _default_chrome_running_probe() -> bool:
    if sys.platform != "darwin":
        raise OSError("Chrome process check is only supported on macOS.")
    from AppKit import NSWorkspace

    running_apps = NSWorkspace.sharedWorkspace().runningApplications()
    return any(app.bundleIdentifier() == CHROME_BUNDLE_ID for app in running_apps)


def _default_command_runner(
    cmd: Sequence[str],
    timeout_sec: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )


def _is_automation_denied(stderr: str) -> bool:
    lowered = stderr.lower()
    return "-1743" in stderr or "not authorized to send apple events" in lowered


def _concise_error_detail(result: subprocess.CompletedProcess[str]) -> str:
    raw = (result.stderr or result.stdout or "").strip()
    if raw:
        first_line = raw.splitlines()[0].strip()
        if first_line:
            return first_line[:200]
    return f"exit code {result.returncode}"


class PermissionChecker:
    """Checks macOS Accessibility and Chrome Automation permissions safely."""

    def __init__(
        self,
        *,
        accessibility_probe: AccessibilityProbe | None = None,
        chrome_running_probe: ChromeRunningProbe | None = None,
        osascript_runner: CommandRunner | None = None,
        open_runner: CommandRunner | None = None,
        osascript_timeout_sec: float = _DEFAULT_OSASCRIPT_TIMEOUT_SEC,
    ) -> None:
        self._accessibility_probe = (
            accessibility_probe
            if accessibility_probe is not None
            else _default_accessibility_probe
        )
        self._chrome_running_probe = (
            chrome_running_probe
            if chrome_running_probe is not None
            else _default_chrome_running_probe
        )
        self._osascript_runner = (
            osascript_runner
            if osascript_runner is not None
            else _default_command_runner
        )
        self._open_runner = (
            open_runner if open_runner is not None else _default_command_runner
        )
        self._osascript_timeout_sec = osascript_timeout_sec

    def check_accessibility(self) -> PermissionCheckResult:
        """Check whether macOS Accessibility trust is granted for this process."""
        try:
            trusted = self._accessibility_probe()
        except Exception as exc:
            return PermissionCheckResult(
                permission="accessibility",
                state=PermissionState.UNKNOWN,
                message=f"Could not determine Accessibility permission: {exc}",
                settings_url=ACCESSIBILITY_SETTINGS_URL,
            )

        if trusted:
            return PermissionCheckResult(
                permission="accessibility",
                state=PermissionState.GRANTED,
                message="Accessibility permission is granted.",
                settings_url=ACCESSIBILITY_SETTINGS_URL,
            )

        return PermissionCheckResult(
            permission="accessibility",
            state=PermissionState.DENIED,
            message=(
                "Accessibility permission is not granted. Enable this app or terminal "
                "in System Settings → Privacy & Security → Accessibility."
            ),
            settings_url=ACCESSIBILITY_SETTINGS_URL,
        )

    def check_chrome_automation(self) -> PermissionCheckResult:
        """Check Chrome Automation permission without launching Google Chrome."""
        try:
            chrome_running = self._chrome_running_probe()
        except Exception as exc:
            return PermissionCheckResult(
                permission="chrome_automation",
                state=PermissionState.UNKNOWN,
                message=f"Could not check whether Google Chrome is running: {exc}",
                settings_url=AUTOMATION_SETTINGS_URL,
            )

        if not chrome_running:
            return PermissionCheckResult(
                permission="chrome_automation",
                state=PermissionState.UNKNOWN,
                message=(
                    "Google Chrome is not running. Open Google Chrome to verify "
                    "Automation permission."
                ),
                settings_url=AUTOMATION_SETTINGS_URL,
            )

        try:
            result = self._osascript_runner(
                ["osascript", "-e", _CHROME_WINDOW_COUNT_SCRIPT],
                self._osascript_timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return PermissionCheckResult(
                permission="chrome_automation",
                state=PermissionState.UNKNOWN,
                message=(
                    "Timed out verifying Google Chrome Automation permission "
                    f"after {self._osascript_timeout_sec:.1f}s."
                ),
                settings_url=AUTOMATION_SETTINGS_URL,
            )
        except Exception as exc:
            return PermissionCheckResult(
                permission="chrome_automation",
                state=PermissionState.UNKNOWN,
                message=f"Could not run osascript probe for Google Chrome: {exc}",
                settings_url=AUTOMATION_SETTINGS_URL,
            )

        if result.returncode == 0:
            return PermissionCheckResult(
                permission="chrome_automation",
                state=PermissionState.GRANTED,
                message="Google Chrome Automation permission is granted.",
                settings_url=AUTOMATION_SETTINGS_URL,
            )

        if _is_automation_denied(result.stderr or ""):
            return PermissionCheckResult(
                permission="chrome_automation",
                state=PermissionState.DENIED,
                message=(
                    "Google Chrome Automation permission is denied (-1743). Allow "
                    "control of Google Chrome in System Settings → Privacy & Security → Automation."
                ),
                settings_url=AUTOMATION_SETTINGS_URL,
            )

        return PermissionCheckResult(
            permission="chrome_automation",
            state=PermissionState.UNKNOWN,
            message=(
                "Could not verify Google Chrome Automation permission: "
                f"{_concise_error_detail(result)}"
            ),
            settings_url=AUTOMATION_SETTINGS_URL,
        )

    def check_all(self) -> PermissionReport:
        """Run both Accessibility and Chrome Automation permission checks."""
        return PermissionReport(
            accessibility=self.check_accessibility(),
            chrome_automation=self.check_chrome_automation(),
        )

    def open_settings(self, url: str) -> bool:
        """Open an allowlisted macOS System Settings privacy pane URL."""
        if not isinstance(url, str) or url not in _ALLOWED_SETTINGS_URLS:
            raise ValidationError(
                "url must be an allowlisted LockIn System Settings URL."
            )
        try:
            result = self._open_runner(["open", url], _OPEN_SETTINGS_TIMEOUT_SEC)
        except Exception:
            return False
        return result.returncode == 0


def format_permission_report(report: PermissionReport) -> str:
    """Format a clean human-readable status summary for CLI output."""
    lines = ["LockIn macOS Permission Status"]
    for label, check in (
        ("Accessibility", report.accessibility),
        ("Chrome Automation", report.chrome_automation),
    ):
        lines.append(f"- {label}: {check.state.value} — {check.message}")
        if check.state != PermissionState.GRANTED:
            lines.append(f"  Settings: {check.settings_url}")
    overall = "READY" if report.all_granted else f"{len(report.missing)} missing"
    lines.append(f"Overall: {overall}")
    return "\n".join(lines)


def main() -> int:
    report = PermissionChecker().check_all()
    print(format_permission_report(report))
    return 0 if report.all_granted else 1


if __name__ == "__main__":
    raise SystemExit(main())
