"""Safe macOS osascript runner wrapper for LockIn."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
import subprocess
import sys
import time
from typing import Any

from lockin.models import LockInError, ValidationError
from lockin.permissions import CHROME_BUNDLE_ID

CHROME_WINDOW_COUNT_SCRIPT = 'tell application "Google Chrome" to count of windows'
_DEFAULT_TIMEOUT_SEC = 2.0

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]
ChromeRunningProbe = Callable[[], bool]


class AppleScriptError(LockInError):
    """Base exception for osascript execution failures."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.returncode = returncode
        self.stderr = stderr


class AppleScriptTimeoutError(AppleScriptError):
    """Raised when osascript exceeds the configured timeout."""


class AppleScriptPermissionError(AppleScriptError):
    """Raised when macOS denies Apple Events automation permission (-1743)."""


class ChromeNotRunningError(AppleScriptError):
    """Raised when Google Chrome is not running."""


@dataclass(frozen=True)
class AppleScriptResult:
    """Captured output and timing metadata from a successful osascript call."""

    stdout: str
    stderr: str
    returncode: int
    duration_ms: float


def _validate_timeout_sec(value: object, field_name: str = "timeout_sec") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field_name} must be a positive finite number.")
    timeout = float(value)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValidationError(f"{field_name} must be a positive finite number.")
    return timeout


def _validate_script(script: object) -> str:
    if not isinstance(script, str) or not script.strip():
        raise ValidationError("script must be a non-empty string.")
    return script


def _validate_args(args: Sequence[str]) -> tuple[str, ...]:
    if isinstance(args, (str, bytes)):
        raise ValidationError("args must be a sequence of strings, not a single string.")
    validated: list[str] = []
    for item in args:
        if not isinstance(item, str):
            raise ValidationError("All entries in args must be strings.")
        validated.append(item)
    return tuple(validated)


def _is_permission_denied(stderr: str) -> bool:
    return "-1743" in stderr or "not authorized to send apple events" in stderr.lower()


def _is_chrome_not_running(stderr: str) -> bool:
    normalized = stderr.lower().replace("\u2019", "'")
    return "-600" in stderr or "application isn't running" in normalized


def _concise_error_detail(stderr: str, stdout: str, returncode: int) -> str:
    raw = (stderr or stdout or "").strip()
    if raw:
        first_line = raw.splitlines()[0].strip()
        if first_line:
            return first_line[:200]
    return f"exit code {returncode}"


def _default_chrome_running_probe() -> bool:
    if sys.platform != "darwin":
        raise OSError("Chrome process check is only supported on macOS.")
    from AppKit import NSWorkspace

    for app in NSWorkspace.sharedWorkspace().runningApplications():
        if bool(app.isTerminated()):
            continue
        if app.bundleIdentifier() == CHROME_BUNDLE_ID:
            return True
    return False


class AppleScriptRunner:
    """Runs AppleScript safely via stdin without interpolating dynamic arguments."""

    def __init__(
        self,
        *,
        default_timeout_sec: float = _DEFAULT_TIMEOUT_SEC,
        subprocess_runner: SubprocessRunner | None = None,
        chrome_running_probe: ChromeRunningProbe | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        self._default_timeout_sec = _validate_timeout_sec(
            default_timeout_sec, "default_timeout_sec"
        )
        self._subprocess_runner: Callable[..., Any] = (
            subprocess_runner if subprocess_runner is not None else subprocess.run
        )
        self._chrome_running_probe = (
            chrome_running_probe
            if chrome_running_probe is not None
            else _default_chrome_running_probe
        )
        self._monotonic_clock = (
            monotonic_clock if monotonic_clock is not None else time.monotonic
        )

    def run_script(
        self,
        script: str,
        *,
        args: Sequence[str] = (),
        timeout_sec: float | None = None,
    ) -> AppleScriptResult:
        """Execute AppleScript via stdin and pass dynamic arguments via argv."""
        valid_script = _validate_script(script)
        valid_args = _validate_args(args)
        effective_timeout = (
            self._default_timeout_sec
            if timeout_sec is None
            else _validate_timeout_sec(timeout_sec, "timeout_sec")
        )

        cmd = ["osascript", "-", *valid_args]
        started = self._monotonic_clock()
        try:
            completed = self._subprocess_runner(
                cmd,
                input=valid_script,
                text=True,
                capture_output=True,
                timeout=effective_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AppleScriptTimeoutError(
                f"osascript timed out after {effective_timeout:.1f}s."
            ) from exc
        except OSError as exc:
            raise AppleScriptError(f"Failed to execute osascript: {exc}") from exc

        duration_ms = max(0.0, (self._monotonic_clock() - started) * 1000.0)
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if completed.returncode == 0:
            return AppleScriptResult(
                stdout=stdout,
                stderr=stderr,
                returncode=0,
                duration_ms=duration_ms,
            )

        detail = _concise_error_detail(stderr, stdout, completed.returncode)
        if _is_permission_denied(stderr):
            raise AppleScriptPermissionError(
                f"Automation permission denied: {detail}",
                returncode=completed.returncode,
                stderr=stderr,
            )
        if _is_chrome_not_running(stderr):
            raise ChromeNotRunningError(
                f"Google Chrome is not running: {detail}",
                returncode=completed.returncode,
                stderr=stderr,
            )
        raise AppleScriptError(
            f"osascript failed: {detail}",
            returncode=completed.returncode,
            stderr=stderr,
        )

    def run_chrome_script(
        self,
        script: str,
        *,
        args: Sequence[str] = (),
        timeout_sec: float | None = None,
    ) -> AppleScriptResult:
        """Run a Chrome AppleScript only if Google Chrome is already running."""
        valid_script = _validate_script(script)
        valid_args = _validate_args(args)
        effective_timeout = (
            self._default_timeout_sec
            if timeout_sec is None
            else _validate_timeout_sec(timeout_sec, "timeout_sec")
        )

        try:
            running = self._chrome_running_probe()
        except Exception as exc:
            raise AppleScriptError(
                f"Could not check whether Google Chrome is running: {exc}"
            ) from exc

        if not running:
            raise ChromeNotRunningError("Google Chrome is not running.")

        return self.run_script(
            valid_script,
            args=valid_args,
            timeout_sec=effective_timeout,
        )


def probe_chrome_windows(runner: AppleScriptRunner | None = None) -> tuple[int, str]:
    """Run the read-only Chrome window-count smoke check and format output."""
    active_runner = runner if runner is not None else AppleScriptRunner()
    try:
        result = active_runner.run_chrome_script(CHROME_WINDOW_COUNT_SCRIPT)
    except ChromeNotRunningError as exc:
        return 1, f"Google Chrome is not running ({exc.message})"
    except AppleScriptPermissionError as exc:
        return 1, f"Chrome Automation permission denied ({exc.message})"
    except AppleScriptError as exc:
        return 1, f"osascript error ({exc.message})"

    window_count = result.stdout.strip()
    return 0, f"Google Chrome windows: {window_count} ({result.duration_ms:.1f} ms)"


def main() -> int:
    exit_code, message = probe_chrome_windows()
    print(message)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
