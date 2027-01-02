"""Unit tests for Google Chrome tab discovery and URL/domain normalisation (M3.2)."""

from __future__ import annotations

from collections.abc import Sequence
import subprocess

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
    ChromeTabInfo,
    FIELD_SEPARATOR,
    LIST_CHROME_TABS_SCRIPT,
    RECORD_SEPARATOR,
    discover_open_tabs,
    extract_domain,
    format_open_tabs,
    normalize_domain,
    normalize_tab_url,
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
