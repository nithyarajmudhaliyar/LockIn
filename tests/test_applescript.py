"""Unit tests for the safe osascript runner wrapper (M3.1)."""

from __future__ import annotations

from collections.abc import Sequence
import math
import subprocess

import pytest

from lockin.applescript import (
    AppleScriptError,
    AppleScriptPermissionError,
    AppleScriptResult,
    AppleScriptRunner,
    AppleScriptTimeoutError,
    CHROME_WINDOW_COUNT_SCRIPT,
    ChromeNotRunningError,
    probe_chrome_windows,
)
from lockin.models import LockInError, ValidationError


class _FakeMonotonicClock:
    def __init__(self, values: list[float]) -> None:
        self._values = list(values)
        self._index = 0

    def __call__(self) -> float:
        value = self._values[min(self._index, len(self._values) - 1)]
        self._index += 1
        return value


def _completed(
    cmd: Sequence[str],
    *,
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


def test_exception_hierarchy() -> None:
    assert issubclass(AppleScriptError, LockInError)
    assert issubclass(AppleScriptTimeoutError, AppleScriptError)
    assert issubclass(AppleScriptPermissionError, AppleScriptError)
    assert issubclass(ChromeNotRunningError, AppleScriptError)


@pytest.mark.parametrize("bad_timeout", [0, -1, -0.1, True, False, math.inf, -math.inf, math.nan])
def test_invalid_default_timeout_raises_validation_error(bad_timeout: object) -> None:
    with pytest.raises(ValidationError):
        AppleScriptRunner(default_timeout_sec=bad_timeout)  # type: ignore[arg-type]


def test_run_script_validation_errors() -> None:
    called = False

    def _runner(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        return _completed(["osascript", "-"])

    runner = AppleScriptRunner(subprocess_runner=_runner)

    for bad_script in ("", "   ", "\n\t", None):
        with pytest.raises(ValidationError):
            runner.run_script(bad_script)  # type: ignore[arg-type]

    for bad_args in ("single-string", b"bytes", [123], ["ok", None]):
        with pytest.raises(ValidationError):
            runner.run_script("return 1", args=bad_args)  # type: ignore[arg-type]

    for bad_timeout in (0, -0.5, False, math.inf, math.nan):
        with pytest.raises(ValidationError):
            runner.run_script("return 1", timeout_sec=bad_timeout)  # type: ignore[arg-type]

    assert not called


def test_run_script_success_passes_stdin_and_argv_and_measures_duration() -> None:
    captured: dict[str, object] = {}

    def _runner(cmd: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = list(cmd)
        captured.update(kwargs)
        return _completed(cmd, returncode=0, stdout="ok\n", stderr="warn\n")

    script = "on run argv\n  return item 1 of argv\nend run"
    clock = _FakeMonotonicClock([5.0, 5.0425])
    runner = AppleScriptRunner(subprocess_runner=_runner, monotonic_clock=clock)

    result = runner.run_script(script, args=["https://example.com", "tab-2"], timeout_sec=1.5)

    assert result == AppleScriptResult(
        stdout="ok\n",
        stderr="warn\n",
        returncode=0,
        duration_ms=pytest.approx(42.5),
    )
    assert captured == {
        "cmd": ["osascript", "-", "https://example.com", "tab-2"],
        "input": script,
        "text": True,
        "capture_output": True,
        "timeout": 1.5,
        "check": False,
    }


def test_run_script_timeout_and_os_error() -> None:
    def _timeout(cmd: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=list(cmd), timeout=kwargs["timeout"])  # type: ignore[arg-type]

    with pytest.raises(AppleScriptTimeoutError, match="timed out"):
        AppleScriptRunner(subprocess_runner=_timeout).run_script("return 1", timeout_sec=1.2)

    def _missing(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("osascript not found")

    with pytest.raises(AppleScriptError, match="osascript not found"):
        AppleScriptRunner(subprocess_runner=_missing).run_script("return 1")


@pytest.mark.parametrize(
    "stderr",
    [
        "execution error: Google Chrome got an error: Not authorized to send Apple events to Google Chrome. (-1743)",
        "not authorized to send apple events",
    ],
)
def test_run_script_maps_permission_denied(stderr: str) -> None:
    runner = AppleScriptRunner(
        subprocess_runner=lambda cmd, **_kw: _completed(cmd, returncode=1, stderr=stderr)
    )
    with pytest.raises(AppleScriptPermissionError) as exc_info:
        runner.run_script("return 1")
    assert exc_info.value.returncode == 1
    assert exc_info.value.stderr == stderr


@pytest.mark.parametrize(
    "stderr",
    [
        "execution error: Application isn't running. (-600)",
        "Application isn't running.",
        "Application isn\u2019t running.",
    ],
)
def test_run_script_maps_chrome_not_running(stderr: str) -> None:
    runner = AppleScriptRunner(
        subprocess_runner=lambda cmd, **_kw: _completed(cmd, returncode=1, stderr=stderr)
    )
    with pytest.raises(ChromeNotRunningError) as exc_info:
        runner.run_script("return 1")
    assert exc_info.value.returncode == 1


def test_run_script_maps_generic_error_concisely() -> None:
    runner = AppleScriptRunner(
        subprocess_runner=lambda cmd, **_kw: _completed(
            cmd,
            returncode=2,
            stderr="syntax error: Expected end of line\nsecond detail line",
        )
    )
    with pytest.raises(AppleScriptError) as exc_info:
        runner.run_script("invalid(")
    assert type(exc_info.value) is AppleScriptError
    assert exc_info.value.returncode == 2
    assert "Expected end of line" in exc_info.value.message
    assert "second detail line" not in exc_info.value.message


def test_run_chrome_script_guards_closed_chrome_and_probe_errors() -> None:
    calls = 0

    def _runner(cmd: Sequence[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        return _completed(cmd, returncode=0, stdout="3\n")

    # Validation happens before probe or subprocess.
    probe_calls = 0

    def _counting_probe() -> bool:
        nonlocal probe_calls
        probe_calls += 1
        return False

    closed_runner = AppleScriptRunner(
        subprocess_runner=_runner,
        chrome_running_probe=_counting_probe,
    )
    with pytest.raises(ValidationError):
        closed_runner.run_chrome_script("   ")
    assert probe_calls == 0

    with pytest.raises(ChromeNotRunningError):
        closed_runner.run_chrome_script(CHROME_WINDOW_COUNT_SCRIPT)
    assert probe_calls == 1
    assert calls == 0

    def _broken_probe() -> bool:
        raise RuntimeError("workspace down")

    broken_runner = AppleScriptRunner(
        subprocess_runner=_runner,
        chrome_running_probe=_broken_probe,
    )
    with pytest.raises(AppleScriptError, match="workspace down"):
        broken_runner.run_chrome_script(CHROME_WINDOW_COUNT_SCRIPT)
    assert calls == 0

    open_runner = AppleScriptRunner(
        subprocess_runner=_runner,
        chrome_running_probe=lambda: True,
        monotonic_clock=_FakeMonotonicClock([1.0, 1.025]),
    )
    result = open_runner.run_chrome_script(CHROME_WINDOW_COUNT_SCRIPT)
    assert result.stdout == "3\n"
    assert result.duration_ms == pytest.approx(25.0)
    assert calls == 1


def test_probe_chrome_windows_cli_formatting() -> None:
    ok_runner = AppleScriptRunner(
        chrome_running_probe=lambda: True,
        subprocess_runner=lambda cmd, **_kw: _completed(cmd, returncode=0, stdout="2\n"),
        monotonic_clock=_FakeMonotonicClock([0.0, 0.0155]),
    )
    code, msg = probe_chrome_windows(ok_runner)
    assert code == 0
    assert msg == "Google Chrome windows: 2 (15.5 ms)"

    closed_runner = AppleScriptRunner(
        chrome_running_probe=lambda: False,
        subprocess_runner=lambda cmd, **_kw: _completed(cmd),
    )
    code, msg = probe_chrome_windows(closed_runner)
    assert code == 1
    assert "not running" in msg

    denied_runner = AppleScriptRunner(
        chrome_running_probe=lambda: True,
        subprocess_runner=lambda cmd, **_kw: _completed(
            cmd, returncode=1, stderr="Not authorized to send Apple events (-1743)"
        ),
    )
    code, msg = probe_chrome_windows(denied_runner)
    assert code == 1
    assert "permission denied" in msg.lower()

    error_runner = AppleScriptRunner(
        chrome_running_probe=lambda: True,
        subprocess_runner=lambda cmd, **_kw: _completed(
            cmd, returncode=1, stderr="unexpected error"
        ),
    )
    code, msg = probe_chrome_windows(error_runner)
    assert code == 1
    assert "unexpected error" in msg
