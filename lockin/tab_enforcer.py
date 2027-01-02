"""Google Chrome tab discovery and URL/domain normalisation for LockIn."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from lockin.applescript import (
    AppleScriptError,
    AppleScriptPermissionError,
    AppleScriptRunner,
    ChromeNotRunningError,
)
from lockin.controller import AllowlistRuleInput
from lockin.models import RuleTargetType, ValidationError

FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"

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


def main() -> int:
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
