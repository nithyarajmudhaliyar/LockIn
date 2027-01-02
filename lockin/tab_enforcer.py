"""Google Chrome tab discovery and URL/domain normalisation for LockIn."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import sys
import threading
import time
from urllib.parse import urlsplit, urlunsplit

from lockin.applescript import (
    AppleScriptError,
    AppleScriptPermissionError,
    AppleScriptRunner,
    ChromeNotRunningError,
)
from lockin.controller import AllowlistRuleInput
from lockin.models import RuleTargetType, ValidationError
from lockin.permissions import CHROME_BUNDLE_ID

FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"
_UTC_ZERO = timedelta(0)
_DEFAULT_POLL_INTERVAL_SEC = 0.75
_CLI_WAIT_SLICE_SEC = 0.1

_NON_WEB_SCHEMES = (
    "javascript:",
    "data:",
    "about:",
    "file:",
    "chrome:",
    "chrome-extension:",
    "mailto:",
)

LIST_CHROME_TABS_SCRIPT = """
set fieldSep to character id 31
set recordSep to character id 30
set outputLines to {}
tell application "Google Chrome"
    set winCount to count of windows
    if winCount is 0 then
        return ""
    end if
    repeat with wIdx from 1 to winCount
        set winRef to window wIdx
        set activeIdx to 0
        if wIdx is 1 then
            try
                set activeIdx to active tab index of winRef
            end try
        end if
        set tabCount to count of tabs of winRef
        repeat with tIdx from 1 to tabCount
            set tabRef to tab tIdx of winRef
            set tabTitle to ""
            set tabUrl to ""
            try
                set tabTitle to title of tabRef as text
            end try
            try
                set tabUrl to URL of tabRef as text
            end try
            set activeFlag to "0"
            if wIdx is 1 and tIdx is activeIdx then
                set activeFlag to "1"
            end if
            set end of outputLines to (wIdx as text) & fieldSep & (tIdx as text) & fieldSep & activeFlag & fieldSep & tabTitle & fieldSep & tabUrl
        end repeat
    end repeat
end tell
set AppleScript's text item delimiters to recordSep
set joinedOutput to outputLines as text
set AppleScript's text item delimiters to ""
return joinedOutput
""".strip()

GET_ACTIVE_CHROME_TAB_SCRIPT = """
set fieldSep to character id 31
tell application "Google Chrome"
    if (count of windows) is 0 then
        return ""
    end if
    set tabIdx to active tab index of front window
    set activeTab to active tab of front window
    set tabTitle to ""
    set tabUrl to ""
    try
        set tabTitle to title of activeTab as text
    end try
    try
        set tabUrl to URL of activeTab as text
    end try
    return "1" & fieldSep & (tabIdx as text) & fieldSep & tabTitle & fieldSep & tabUrl
end tell
""".strip()


def _validate_positive_finite(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field_name} must be a positive finite number.")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValidationError(f"{field_name} must be a positive finite number.")
    return number


def _validate_non_negative_finite(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{field_name} must be a non-negative finite number.")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValidationError(f"{field_name} must be a non-negative finite number.")
    return number


def _validate_utc_datetime(value: object, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValidationError(f"{field_name} must be a timezone-aware UTC datetime.")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset != _UTC_ZERO:
        raise ValidationError(f"{field_name} must be a timezone-aware UTC datetime.")
    return value


def _validate_positive_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"{field_name} must be an integer >= 1.")
    return value


def _validate_port(parsed_url: object) -> int | None:
    try:
        return parsed_url.port  # type: ignore[attr-defined]
    except ValueError as exc:
        raise ValidationError(f"Invalid port in URL/domain: {exc}") from exc


def normalize_domain(value: str) -> str:
    """Normalise a bare domain or http/https URL into a canonical lowercase host."""
    if not isinstance(value, str):
        raise ValidationError("domain must be a non-empty string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError("domain must not be empty.")

    lowered = cleaned.lower()
    if "://" in cleaned:
        parsed = urlsplit(cleaned)
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValidationError(
                f"Unsupported URL scheme for domain normalisation: {parsed.scheme!r}"
            )
        _validate_port(parsed)
        raw_host = parsed.hostname
    else:
        if lowered.startswith(_NON_WEB_SCHEMES):
            raise ValidationError(f"Unsupported URL scheme for domain: {cleaned!r}")
        if any(ch.isspace() for ch in cleaned) or "/" in cleaned or "\\" in cleaned:
            raise ValidationError(f"Invalid hostname: {cleaned!r}")
        parsed = urlsplit(f"https://{cleaned}")
        _validate_port(parsed)
        if parsed.username is not None or parsed.password is not None:
            raise ValidationError(f"Invalid hostname: {cleaned!r}")
        if parsed.path or parsed.query or parsed.fragment:
            raise ValidationError(f"Invalid hostname: {cleaned!r}")
        raw_host = parsed.hostname

    if not raw_host:
        raise ValidationError(f"Could not extract hostname from {cleaned!r}.")

    host = raw_host.rstrip(".").lower()
    if any(ch.isspace() for ch in host) or "/" in host or "\\" in host:
        raise ValidationError(f"Invalid hostname: {host!r}")
    if host.startswith("www."):
        host = host[4:]
    if (
        not host
        or (host == "www" and raw_host.endswith("."))
        or ".." in host
        or host.startswith(".")
    ):
        raise ValidationError(f"Invalid hostname: {cleaned!r}")
    return host


def extract_domain(url: str) -> str | None:
    """Safely extract a normalised domain from an http/https URL, else return None."""
    if not isinstance(url, str):
        return None
    cleaned = url.strip()
    if not cleaned or "://" not in cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    try:
        return normalize_domain(cleaned)
    except ValidationError:
        return None


def _format_netloc(
    scheme: str,
    hostname: str | None,
    port: int | None,
    username: str | None,
    password: str | None,
    fallback_netloc: str,
) -> str:
    if hostname is None:
        return fallback_netloc
    host_lower = hostname.lower()
    host_part = f"[{host_lower}]" if ":" in host_lower else host_lower

    default_port = 80 if scheme == "http" else 443 if scheme == "https" else None
    port_part = f":{port}" if port is not None and port != default_port else ""

    auth_part = ""
    if username is not None:
        auth_part = username if password is None else f"{username}:{password}"
        auth_part = f"{auth_part}@"
    return f"{auth_part}{host_part}{port_part}"


def normalize_tab_url(url: str) -> str:
    """Normalise a tab URL (lowercase scheme/host, drop fragment & default port)."""
    if not isinstance(url, str):
        raise ValidationError("url must be a non-empty string.")
    cleaned = url.strip()
    if not cleaned:
        raise ValidationError("url must not be empty.")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if not scheme:
        raise ValidationError("url must include a scheme.")
    port = _validate_port(parsed)
    if scheme in ("http", "https") and not parsed.hostname:
        raise ValidationError(f"Invalid http/https URL: {cleaned!r}")

    netloc = _format_netloc(
        scheme,
        parsed.hostname,
        port,
        parsed.username,
        parsed.password,
        parsed.netloc,
    )
    return urlunsplit((scheme, netloc, parsed.path, parsed.query, ""))


@dataclass(frozen=True)
class ChromeTabInfo:
    """Snapshot of one open Google Chrome tab."""

    window_index: int
    tab_index: int
    title: str
    url: str
    domain: str | None
    is_active: bool = False

    def __post_init__(self) -> None:
        _validate_positive_int(self.window_index, "window_index")
        _validate_positive_int(self.tab_index, "tab_index")

    def to_rule_input(
        self,
        target_type: RuleTargetType = RuleTargetType.DOMAIN,
    ) -> AllowlistRuleInput:
        """Convert this open tab into a DOMAIN or TAB_URL allowlist rule input."""
        if not isinstance(target_type, RuleTargetType) or target_type not in (
            RuleTargetType.DOMAIN,
            RuleTargetType.TAB_URL,
        ):
            raise ValidationError(
                "target_type for a Chrome tab must be RuleTargetType.DOMAIN or TAB_URL."
            )

        display_name = self.title.strip() or self.domain or self.url.strip()
        if target_type == RuleTargetType.DOMAIN:
            if self.domain is None:
                raise ValidationError(
                    "Cannot create a DOMAIN rule for a tab without an http/https domain."
                )
            target_value = self.domain
        else:
            target_value = normalize_tab_url(self.url)

        return AllowlistRuleInput(
            target_type=target_type,
            target_value=target_value,
            display_name=display_name,
        )


def parse_chrome_tabs_output(raw_output: str) -> list[ChromeTabInfo]:
    """Parse ASCII-delimited Chrome tab discovery output into ChromeTabInfo items."""
    cleaned = raw_output.removesuffix("\n").removesuffix("\r")
    if not cleaned:
        return []

    tabs: list[ChromeTabInfo] = []
    for record in cleaned.split(RECORD_SEPARATOR):
        parts = record.split(FIELD_SEPARATOR)
        if len(parts) != 5:
            raise AppleScriptError(
                f"Malformed Chrome tab record: expected 5 fields, got {len(parts)}."
            )
        win_raw, tab_raw, active_raw, title, url = parts
        try:
            window_index = int(win_raw)
            tab_index = int(tab_raw)
        except ValueError as exc:
            raise AppleScriptError(
                f"Malformed Chrome tab index in record: ({win_raw!r}, {tab_raw!r})."
            ) from exc
        if active_raw not in ("0", "1"):
            raise AppleScriptError(
                f"Malformed active tab flag in record: {active_raw!r}."
            )
        try:
            tabs.append(
                ChromeTabInfo(
                    window_index=window_index,
                    tab_index=tab_index,
                    title=title,
                    url=url,
                    domain=extract_domain(url),
                    is_active=(active_raw == "1"),
                )
            )
        except ValidationError as exc:
            raise AppleScriptError(f"Invalid Chrome tab metadata: {exc}") from exc

    return tabs


def discover_open_tabs(
    runner: AppleScriptRunner | None = None,
    *,
    timeout_sec: float | None = None,
) -> list[ChromeTabInfo]:
    """Discover all currently open Google Chrome tabs via read-only AppleScript."""
    active_runner = runner if runner is not None else AppleScriptRunner()
    result = active_runner.run_chrome_script(
        LIST_CHROME_TABS_SCRIPT,
        timeout_sec=timeout_sec,
    )
    return parse_chrome_tabs_output(result.stdout)


@dataclass(frozen=True)
class ActiveTabEvent:
    """Observed frontmost Google Chrome active-tab sample."""

    tab: ChromeTabInfo
    occurred_at: datetime
    poll_duration_ms: float

    def __post_init__(self) -> None:
        _validate_utc_datetime(self.occurred_at, "occurred_at")
        _validate_non_negative_finite(self.poll_duration_ms, "poll_duration_ms")


def parse_active_tab_output(raw_output: str) -> ChromeTabInfo | None:
    """Parse single-tab AppleScript output into ChromeTabInfo, or None if 0 windows."""
    cleaned = raw_output.removesuffix("\n").removesuffix("\r")
    if not cleaned or not cleaned.strip():
        return None

    parts = cleaned.split(FIELD_SEPARATOR)
    if len(parts) != 4:
        raise AppleScriptError(
            f"Malformed active Chrome tab record: expected 4 fields, got {len(parts)}."
        )
    win_raw, tab_raw, title, url = parts
    try:
        window_index = int(win_raw)
        tab_index = int(tab_raw)
    except ValueError as exc:
        raise AppleScriptError(
            f"Malformed active Chrome tab index: ({win_raw!r}, {tab_raw!r})."
        ) from exc
    try:
        return ChromeTabInfo(
            window_index=window_index,
            tab_index=tab_index,
            title=title,
            url=url,
            domain=extract_domain(url),
            is_active=True,
        )
    except ValidationError as exc:
        raise AppleScriptError(f"Invalid active Chrome tab metadata: {exc}") from exc


def get_active_tab(
    runner: AppleScriptRunner | None = None,
    *,
    timeout_sec: float | None = None,
) -> tuple[ChromeTabInfo | None, float]:
    """Read only the active tab of Chrome's front window and return (tab, duration_ms)."""
    active_runner = runner if runner is not None else AppleScriptRunner()
    result = active_runner.run_chrome_script(
        GET_ACTIVE_CHROME_TAB_SCRIPT,
        timeout_sec=timeout_sec,
    )
    return parse_active_tab_output(result.stdout), result.duration_ms


def _default_chrome_frontmost_probe() -> bool:
    if sys.platform != "darwin":
        raise OSError("Frontmost app check is only supported on macOS.")
    from AppKit import NSWorkspace

    frontmost = NSWorkspace.sharedWorkspace().frontmostApplication()
    if frontmost is None or bool(frontmost.isTerminated()):
        return False
    return frontmost.bundleIdentifier() == CHROME_BUNDLE_ID


class ActiveTabPoller:
    """Polls Google Chrome's active tab only while Chrome is frontmost."""

    def __init__(
        self,
        on_active_tab: Callable[[ActiveTabEvent], None],
        *,
        runner: AppleScriptRunner | None = None,
        poll_interval_sec: float = _DEFAULT_POLL_INTERVAL_SEC,
        emit_unchanged: bool = False,
        chrome_frontmost_probe: Callable[[], bool] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._poll_interval_sec = _validate_positive_finite(
            poll_interval_sec, "poll_interval_sec"
        )
        self._on_active_tab = on_active_tab
        self._runner = runner if runner is not None else AppleScriptRunner()
        self._emit_unchanged = emit_unchanged
        self._chrome_frontmost_probe = (
            chrome_frontmost_probe
            if chrome_frontmost_probe is not None
            else _default_chrome_frontmost_probe
        )
        self._on_error = on_error
        self._clock = (
            clock if clock is not None else (lambda: datetime.now(timezone.utc))
        )
        self._last_key: tuple[int, int, str] | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _report_error(self, exc: Exception) -> None:
        if self._on_error is None:
            return
        try:
            self._on_error(exc)
        except Exception:
            pass

    def poll_once(self) -> ActiveTabEvent | None:
        """Run one guarded poll cycle without crashing on transient errors."""
        try:
            chrome_frontmost = self._chrome_frontmost_probe()
        except Exception as exc:
            self._last_key = None
            self._report_error(exc)
            return None

        if not chrome_frontmost:
            self._last_key = None
            return None

        try:
            tab, duration_ms = get_active_tab(self._runner)
        except Exception as exc:
            self._last_key = None
            self._report_error(exc)
            return None

        if tab is None:
            self._last_key = None
            return None

        key = (tab.window_index, tab.tab_index, tab.url)
        if not self._emit_unchanged and key == self._last_key:
            return None

        self._last_key = key
        try:
            event = ActiveTabEvent(
                tab=tab,
                occurred_at=self._clock(),
                poll_duration_ms=duration_ms,
            )
            self._on_active_tab(event)
            return event
        except Exception as exc:
            self._report_error(exc)
            return None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(timeout=self._poll_interval_sec)

    def start(self) -> None:
        """Start the background polling daemon thread idempotently."""
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_loop,
                name="lockin-tab-poller",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self, timeout_sec: float = 2.0) -> None:
        """Signal the polling thread to exit immediately and join it cleanly."""
        with self._lifecycle_lock:
            thread = self._thread
            self._stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout_sec)
        with self._lifecycle_lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    def __enter__(self) -> ActiveTabPoller:
        self.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.stop()


def format_active_tab_event(event: ActiveTabEvent) -> str:
    """Format one active-tab poll event for CLI output."""
    ts = event.occurred_at.isoformat(timespec="milliseconds")
    title = " ".join(event.tab.title.split()) or "(untitled)"
    domain_label = event.tab.domain if event.tab.domain is not None else "(internal)"
    return (
        f"{ts} | [{event.tab.window_index}:{event.tab.tab_index}] "
        f"{title} | {domain_label} ({event.poll_duration_ms:.1f} ms)"
    )


def format_open_tabs(tabs: Sequence[ChromeTabInfo]) -> str:
    """Format discovered Chrome tabs for human-readable CLI output."""
    lines = [f"Open Google Chrome Tabs ({len(tabs)}):"]
    if not tabs:
        lines.append("  (none)")
        return "\n".join(lines)

    for tab in tabs:
        active_marker = " [active]" if tab.is_active else ""
        title = " ".join(tab.title.split()) or "(untitled)"
        domain_label = tab.domain if tab.domain is not None else "(internal)"
        lines.append(
            f"  [{tab.window_index}:{tab.tab_index}]{active_marker} "
            f"{title} | {domain_label} | {tab.url}"
        )
    return "\n".join(lines)


def _poll_active_tabs_cli(duration_sec: float, interval_sec: float) -> int:
    def _on_tab(event: ActiveTabEvent) -> None:
        print(format_active_tab_event(event), flush=True)

    def _on_error(exc: Exception) -> None:
        print(f"poll error ({type(exc).__name__}): {exc}", flush=True)

    poller = ActiveTabPoller(
        on_active_tab=_on_tab,
        poll_interval_sec=interval_sec,
        on_error=_on_error,
    )
    waiter = threading.Event()
    deadline = time.monotonic() + duration_sec if duration_sec > 0 else None
    mode = f"for {duration_sec:.1f}s" if duration_sec > 0 else "until Ctrl+C"
    print(f"Polling active Chrome tab {mode} (interval={interval_sec:.2f}s)...", flush=True)
    with poller:
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    waiter.wait(timeout=min(_CLI_WAIT_SLICE_SEC, remaining))
                else:
                    waiter.wait(timeout=_CLI_WAIT_SLICE_SEC)
        except KeyboardInterrupt:
            pass
    print("Stopped polling active Chrome tab.", flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Discover open Google Chrome tabs or poll the active tab."
    )
    parser.add_argument(
        "--poll",
        nargs="?",
        const=0.0,
        default=None,
        type=float,
        metavar="SECONDS",
        help="Poll Chrome's active tab for SECONDS (0 or omitted = until Ctrl+C).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=_DEFAULT_POLL_INTERVAL_SEC,
        metavar="SECONDS",
        help="Polling interval in seconds for --poll (default: 0.75).",
    )
    args = parser.parse_args(argv)

    if args.poll is not None:
        if not math.isfinite(args.poll) or args.poll < 0:
            parser.error("--poll SECONDS must be a finite number >= 0.")
        if not math.isfinite(args.interval) or args.interval <= 0:
            parser.error("--interval SECONDS must be a positive finite number.")
        return _poll_active_tabs_cli(args.poll, args.interval)

    try:
        tabs = discover_open_tabs()
    except ChromeNotRunningError as exc:
        print(f"Google Chrome is not running: {exc.message}")
        return 1
    except AppleScriptPermissionError as exc:
        print(f"Chrome Automation permission denied: {exc.message}")
        return 1
    except AppleScriptError as exc:
        print(f"Failed to list Google Chrome tabs: {exc.message}")
        return 1

    print(format_open_tabs(tabs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
