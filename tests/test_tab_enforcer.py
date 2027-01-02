"""Unit tests for Google Chrome tab discovery and URL/domain normalisation (M3.2)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import math
import subprocess
import threading

import pytest

from lockin.applescript import (
    AppleScriptError,
    AppleScriptPermissionError,
    AppleScriptRunner,
    ChromeNotRunningError,
)
from lockin.controller import AllowlistRuleInput
from lockin.models import RuleTargetType, ValidationError
from lockin.tab_enforcer import (
    ActiveTabEvent,
    ActiveTabPoller,
    ChromeTabInfo,
    FIELD_SEPARATOR,
    GET_ACTIVE_CHROME_TAB_SCRIPT,
    LIST_CHROME_TABS_SCRIPT,
    RECORD_SEPARATOR,
    discover_open_tabs,
    extract_domain,
    format_active_tab_event,
    format_open_tabs,
    get_active_tab,
    normalize_domain,
    normalize_tab_url,
    parse_active_tab_output,
    parse_chrome_tabs_output,
)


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


def _make_record(
    win_idx: int | str,
    tab_idx: int | str,
    active: str,
    title: str,
    url: str,
) -> str:
    return FIELD_SEPARATOR.join([str(win_idx), str(tab_idx), active, title, url])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("WWW.LeetCode.com.", "leetcode.com"),
        ("Mail.Google.com:443", "mail.google.com"),
        ("  https://www.youtube.com/watch?v=123#t=10  ", "youtube.com"),
        ("http://DOCS.Python.org:80/3/library/", "docs.python.org"),
        ("github.com", "github.com"),
        ("www.sub.example.com", "sub.example.com"),
    ],
)
def test_normalize_domain_valid(raw: str, expected: str) -> None:
    assert normalize_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "chrome://settings",
        "file:///tmp/notes.html",
        "javascript:alert(1)",
        "javascript:123",
        "about:blank",
        "data:text/html,hi",
        "ftp://example.com",
        "bad host.com",
        "leetcode.com/problems/two-sum",
        "example.com\\path",
        "www.",
        "example.com:notaport",
    ],
)
def test_normalize_domain_invalid(raw: str) -> None:
    with pytest.raises(ValidationError):
        normalize_domain(raw)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.GitHub.com:443/org/repo?tab=readme", "github.com"),
        ("http://mail.google.com:80/mail/u/0/#inbox", "mail.google.com"),
        ("http://localhost:3000/dashboard", "localhost"),
        ("chrome://settings", None),
        ("chrome-extension://abcdef/popup.html", None),
        ("about:blank", None),
        ("file:///tmp/a.html", None),
        ("data:text/plain,hello", None),
        ("", None),
        ("not-a-url", None),
    ],
)
def test_extract_domain(url: str, expected: str | None) -> None:
    assert extract_domain(url) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "  HTTPS://WWW.Example.COM:443/path/to/page?a=1&b=2#section  ",
            "https://www.example.com/path/to/page?a=1&b=2",
        ),
        ("http://example.com:80/docs#top", "http://example.com/docs"),
        ("http://localhost:3000/app?x=1#hash", "http://localhost:3000/app?x=1"),
        ("https://[::1]:8443/test#frag", "https://[::1]:8443/test"),
        ("chrome://settings#sync", "chrome://settings"),
    ],
)
def test_normalize_tab_url_valid(raw: str, expected: str) -> None:
    assert normalize_tab_url(raw) == expected


@pytest.mark.parametrize("bad_url", ["", "   ", "example.com/no-scheme", "http://"])
def test_normalize_tab_url_invalid(bad_url: str) -> None:
    with pytest.raises(ValidationError):
        normalize_tab_url(bad_url)


def test_chrome_tab_info_validation_and_to_rule_input() -> None:
    for bad_win, bad_tab in [(0, 1), (1, 0), (-1, 1), (True, 1), (1, False)]:
        with pytest.raises(ValidationError):
            ChromeTabInfo(
                window_index=bad_win,  # type: ignore[arg-type]
                tab_index=bad_tab,  # type: ignore[arg-type]
                title="Tab",
                url="https://leetcode.com",
                domain="leetcode.com",
            )

    web_tab = ChromeTabInfo(
        window_index=1,
        tab_index=2,
        title="  LeetCode Problems  ",
        url="HTTPS://LeetCode.com:443/problemset/?page=1#top",
        domain="leetcode.com",
        is_active=True,
    )
    assert web_tab.to_rule_input(RuleTargetType.DOMAIN) == AllowlistRuleInput(
        target_type=RuleTargetType.DOMAIN,
        target_value="leetcode.com",
        display_name="LeetCode Problems",
    )
    assert web_tab.to_rule_input(RuleTargetType.TAB_URL) == AllowlistRuleInput(
        target_type=RuleTargetType.TAB_URL,
        target_value="https://leetcode.com/problemset/?page=1",
        display_name="LeetCode Problems",
    )

    blank_title_tab = ChromeTabInfo(1, 1, "   ", "https://github.com", "github.com")
    assert blank_title_tab.to_rule_input().display_name == "github.com"

    internal_tab = ChromeTabInfo(1, 3, "", "chrome://settings", None)
    assert internal_tab.to_rule_input(RuleTargetType.TAB_URL).display_name == (
        "chrome://settings"
    )
    with pytest.raises(ValidationError):
        internal_tab.to_rule_input(RuleTargetType.DOMAIN)

    for unsupported in (RuleTargetType.APP, RuleTargetType.PWA):
        with pytest.raises(ValidationError):
            web_tab.to_rule_input(unsupported)


def test_parse_chrome_tabs_output_special_chars_and_empty() -> None:
    assert parse_chrome_tabs_output("") == []
    assert parse_chrome_tabs_output("\n") == []

    tricky_title = 'Docs, "Quotes" | Line 1\nLine 2'
    raw = RECORD_SEPARATOR.join(
        [
            _make_record(1, 1, "0", tricky_title, "https://www.github.com/org/repo?x=1"),
            _make_record(1, 2, "1", "Settings", "chrome://settings"),
            _make_record(2, 1, "0", "Blank URL", ""),
        ]
    ) + "\n"

    tabs = parse_chrome_tabs_output(raw)
    assert len(tabs) == 3
    assert tabs[0] == ChromeTabInfo(
        window_index=1,
        tab_index=1,
        title=tricky_title,
        url="https://www.github.com/org/repo?x=1",
        domain="github.com",
        is_active=False,
    )
    assert tabs[1].is_active is True
    assert tabs[1].domain is None
    assert tabs[2].window_index == 2
    assert tabs[2].url == ""
    assert tabs[2].domain is None

    formatted = format_open_tabs(tabs)
    assert "Open Google Chrome Tabs (3):" in formatted
    assert "[1:2] [active] Settings | (internal) | chrome://settings" in formatted
    assert "Line 1 Line 2" in formatted


@pytest.mark.parametrize(
    "bad_raw",
    [
        "1\x1f2\x1f0\x1fOnlyFourFields",
        "x\x1f1\x1f0\x1fTitle\x1fhttps://example.com",
        "1\x1f1\x1f2\x1fTitle\x1fhttps://example.com",
        "0\x1f1\x1f0\x1fTitle\x1fhttps://example.com",
    ],
)
def test_parse_chrome_tabs_output_rejects_malformed_records(bad_raw: str) -> None:
    with pytest.raises(AppleScriptError):
        parse_chrome_tabs_output(bad_raw)


def test_discover_open_tabs_and_error_propagation() -> None:
    seen_script: dict[str, object] = {}
    sample = _make_record(1, 1, "1", "LeetCode", "https://leetcode.com/problems/") + "\n"

    def _ok_runner(cmd: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen_script["input"] = kwargs["input"]
        seen_script["timeout"] = kwargs["timeout"]
        return _completed(cmd, returncode=0, stdout=sample)

    tabs = discover_open_tabs(
        AppleScriptRunner(chrome_running_probe=lambda: True, subprocess_runner=_ok_runner),
        timeout_sec=1.5,
    )
    assert seen_script["input"] == LIST_CHROME_TABS_SCRIPT
    assert seen_script["timeout"] == 1.5
    assert len(tabs) == 1
    assert tabs[0].domain == "leetcode.com"

    closed_runner = AppleScriptRunner(
        chrome_running_probe=lambda: False,
        subprocess_runner=_ok_runner,
    )
    with pytest.raises(ChromeNotRunningError):
        discover_open_tabs(closed_runner)

    denied_runner = AppleScriptRunner(
        chrome_running_probe=lambda: True,
        subprocess_runner=lambda cmd, **_kw: _completed(
            cmd, returncode=1, stderr="Not authorized to send Apple events (-1743)"
        ),
    )
    with pytest.raises(AppleScriptPermissionError):
        discover_open_tabs(denied_runner)


def _utc(hour: int = 10, minute: int = 0) -> datetime:
    return datetime(2027, 1, 2, hour, minute, tzinfo=timezone.utc)


def _active_record(
    win_idx: int | str,
    tab_idx: int | str,
    title: str,
    url: str,
) -> str:
    return FIELD_SEPARATOR.join([str(win_idx), str(tab_idx), title, url]) + "\n"


def test_parse_active_tab_output_and_get_active_tab() -> None:
    assert parse_active_tab_output("") is None
    assert parse_active_tab_output("   \n") is None

    title = 'PR, "Review" | Line 1\nLine 2'
    tab = parse_active_tab_output(
        _active_record(1, 3, title, "https://www.github.com/org/repo/pull/42")
    )
    assert tab == ChromeTabInfo(
        window_index=1,
        tab_index=3,
        title=title,
        url="https://www.github.com/org/repo/pull/42",
        domain="github.com",
        is_active=True,
    )

    for bad_raw in (
        "1\x1f2\x1fOnlyThree",
        "x\x1f2\x1fTitle\x1fhttps://example.com",
        "0\x1f2\x1fTitle\x1fhttps://example.com",
    ):
        with pytest.raises(AppleScriptError):
            parse_active_tab_output(bad_raw)

    seen: dict[str, object] = {}

    def _runner(cmd: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen["script"] = kwargs["input"]
        return _completed(
            cmd,
            returncode=0,
            stdout=_active_record(1, 2, "LeetCode", "https://leetcode.com/problems/"),
        )

    times = iter([10.0, 10.032])
    fetched, duration_ms = get_active_tab(
        AppleScriptRunner(
            chrome_running_probe=lambda: True,
            subprocess_runner=_runner,
            monotonic_clock=lambda: next(times),
        )
    )
    assert seen["script"] == GET_ACTIVE_CHROME_TAB_SCRIPT
    assert fetched is not None and fetched.domain == "leetcode.com"
    assert fetched.is_active is True
    assert duration_ms == pytest.approx(32.0)

    empty_tab, _ = get_active_tab(
        AppleScriptRunner(
            chrome_running_probe=lambda: True,
            subprocess_runner=lambda cmd, **_kw: _completed(cmd, returncode=0, stdout="\n"),
        )
    )
    assert empty_tab is None


def test_active_tab_event_validation_and_format() -> None:
    tab = ChromeTabInfo(1, 2, "Docs\nPage", "https://docs.python.org", "docs.python.org", True)
    ist = timezone(timedelta(hours=5, minutes=30))

    with pytest.raises(ValidationError):
        ActiveTabEvent(tab=tab, occurred_at=datetime(2027, 1, 2, 10, 0), poll_duration_ms=5.0)
    with pytest.raises(ValidationError):
        ActiveTabEvent(
            tab=tab,
            occurred_at=datetime(2027, 1, 2, 10, 0, tzinfo=ist),
            poll_duration_ms=5.0,
        )
    for bad_ms in (-0.1, math.nan, math.inf, True, False):
        with pytest.raises(ValidationError):
            ActiveTabEvent(
                tab=tab,
                occurred_at=_utc(),
                poll_duration_ms=bad_ms,  # type: ignore[arg-type]
            )

    event = ActiveTabEvent(tab=tab, occurred_at=_utc(14, 5), poll_duration_ms=18.44)
    formatted = format_active_tab_event(event)
    assert "[1:2]" in formatted
    assert "Docs Page" in formatted
    assert "docs.python.org" in formatted
    assert "(18.4 ms)" in formatted


def test_poller_skips_when_chrome_background_and_deduplicates() -> None:
    frontmost = False
    current_stdout = _active_record(1, 1, "LeetCode", "https://leetcode.com/problems/1")
    runner_calls = 0
    events: list[ActiveTabEvent] = []

    def _subprocess(cmd: Sequence[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        nonlocal runner_calls
        runner_calls += 1
        return _completed(cmd, returncode=0, stdout=current_stdout)

    runner = AppleScriptRunner(chrome_running_probe=lambda: True, subprocess_runner=_subprocess)
    poller = ActiveTabPoller(
        events.append,
        runner=runner,
        chrome_frontmost_probe=lambda: frontmost,
        clock=lambda: _utc(15, 0),
    )

    # Background: never invokes osascript.
    assert poller.poll_once() is None
    assert runner_calls == 0

    # Frontmost: emits first event, suppresses duplicate poll.
    frontmost = True
    ev1 = poller.poll_once()
    assert ev1 is not None and ev1.tab.domain == "leetcode.com"
    assert ev1.tab.is_active is True
    assert ev1.occurred_at == _utc(15, 0)
    assert poller.poll_once() is None
    assert len(events) == 1

    # URL change on same tab emits again.
    current_stdout = _active_record(1, 1, "LeetCode 2", "https://leetcode.com/problems/2")
    assert poller.poll_once() is not None
    assert len(events) == 2

    # Tab index switch emits again.
    current_stdout = _active_record(1, 2, "GitHub", "https://github.com")
    assert poller.poll_once() is not None
    assert len(events) == 3

    # Chrome goes to background -> resets dedup key so returning re-emits immediately.
    frontmost = False
    assert poller.poll_once() is None
    frontmost = True
    assert poller.poll_once() is not None
    assert len(events) == 4


def test_poller_emit_unchanged_and_zero_windows_reset() -> None:
    current_stdout = _active_record(1, 1, "Docs", "https://docs.python.org")
    events: list[ActiveTabEvent] = []
    runner = AppleScriptRunner(
        chrome_running_probe=lambda: True,
        subprocess_runner=lambda cmd, **_kw: _completed(cmd, returncode=0, stdout=current_stdout),
    )

    always = ActiveTabPoller(
        events.append,
        runner=runner,
        emit_unchanged=True,
        chrome_frontmost_probe=lambda: True,
        clock=lambda: _utc(15, 5),
    )
    assert always.poll_once() is not None
    assert always.poll_once() is not None
    assert len(events) == 2

    events.clear()
    dedup = ActiveTabPoller(
        events.append,
        runner=runner,
        emit_unchanged=False,
        chrome_frontmost_probe=lambda: True,
        clock=lambda: _utc(15, 5),
    )
    assert dedup.poll_once() is not None
    current_stdout = "\n"
    assert dedup.poll_once() is None
    current_stdout = _active_record(1, 1, "Docs", "https://docs.python.org")
    assert dedup.poll_once() is not None
    assert len(events) == 2


def test_poller_routes_errors_to_on_error_without_raising() -> None:
    errors: list[Exception] = []
    events: list[ActiveTabEvent] = []
    mode = "ok"

    def _frontmost() -> bool:
        if mode == "probe_error":
            raise RuntimeError("workspace failure")
        return True

    def _subprocess(cmd: Sequence[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        if mode == "denied":
            return _completed(cmd, returncode=1, stderr="Not authorized to send Apple events (-1743)")
        return _completed(
            cmd, returncode=0, stdout=_active_record(1, 1, "GitHub", "https://github.com")
        )

    runner = AppleScriptRunner(
        chrome_running_probe=lambda: mode != "closed",
        subprocess_runner=_subprocess,
    )

    def _on_tab(ev: ActiveTabEvent) -> None:
        if mode == "callback_error":
            raise ValueError("consumer boom")
        events.append(ev)

    poller = ActiveTabPoller(
        _on_tab,
        runner=runner,
        chrome_frontmost_probe=_frontmost,
        on_error=errors.append,
        clock=lambda: _utc(15, 10),
    )

    assert poller.poll_once() is not None

    mode = "closed"
    assert poller.poll_once() is None
    assert isinstance(errors[-1], ChromeNotRunningError)

    mode = "denied"
    assert poller.poll_once() is None
    assert isinstance(errors[-1], AppleScriptPermissionError)

    mode = "probe_error"
    assert poller.poll_once() is None
    assert isinstance(errors[-1], RuntimeError)

    # Error reset the dedup key, so recovering re-emits even for the same tab.
    mode = "ok"
    assert poller.poll_once() is not None
    assert len(events) == 2

    # Callback error on new tab is caught and routed to on_error.
    mode = "callback_error"
    poller._last_key = None
    assert poller.poll_once() is None
    assert isinstance(errors[-1], ValueError)


def test_poller_validation_idempotency_and_background_thread() -> None:
    for bad_interval in (0, -0.5, True, math.inf, math.nan):
        with pytest.raises(ValidationError):
            ActiveTabPoller(lambda _e: None, poll_interval_sec=bad_interval)  # type: ignore[arg-type]

    seen = threading.Event()
    events: list[ActiveTabEvent] = []
    runner = AppleScriptRunner(
        chrome_running_probe=lambda: True,
        subprocess_runner=lambda cmd, **_kw: _completed(
            cmd, returncode=0, stdout=_active_record(1, 1, "LeetCode", "https://leetcode.com")
        ),
    )

    def _on_tab(ev: ActiveTabEvent) -> None:
        events.append(ev)
        seen.set()

    poller = ActiveTabPoller(
        _on_tab,
        runner=runner,
        poll_interval_sec=0.01,
        chrome_frontmost_probe=lambda: True,
        clock=lambda: _utc(15, 15),
    )
    assert not poller.is_running
    poller.stop()  # safe before start

    with poller:
        assert poller.is_running
        first_thread = poller._thread
        poller.start()  # idempotent
        assert poller._thread is first_thread
        assert seen.wait(timeout=2.0)

    assert not poller.is_running
    poller.stop()  # idempotent
    assert len(events) == 1
