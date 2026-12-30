"""macOS running app and Chrome PWA discovery for LockIn."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
import sys

from lockin.controller import AllowlistRuleInput
from lockin.models import RuleTargetType

CHROME_PWA_BUNDLE_PREFIX = "com.google.Chrome.app."


@dataclass(frozen=True)
class RunningAppInfo:
    """Snapshot of a user-facing running macOS application or Chrome PWA."""

    bundle_id: str
    display_name: str
    pid: int
    target_type: RuleTargetType
    is_active: bool = False

    def to_rule_input(self) -> AllowlistRuleInput:
        """Convert this discovered app/PWA into a session allowlist rule input."""
        return AllowlistRuleInput(
            target_type=self.target_type,
            target_value=self.bundle_id,
            display_name=self.display_name,
        )


def classify_app_target_type(bundle_id: str) -> RuleTargetType:
    """Classify a bundle identifier as a Chrome PWA shim or regular macOS app."""
    if bundle_id.startswith(CHROME_PWA_BUNDLE_PREFIX):
        return RuleTargetType.PWA
    return RuleTargetType.APP


def _default_running_apps_provider() -> Sequence[object]:
    if sys.platform != "darwin":
        raise OSError("Running app discovery is only supported on macOS.")
    from AppKit import NSWorkspace

    return NSWorkspace.sharedWorkspace().runningApplications()


def _default_regular_activation_policy() -> int:
    if sys.platform != "darwin":
        raise OSError("Running app discovery is only supported on macOS.")
    from AppKit import NSApplicationActivationPolicyRegular

    return int(NSApplicationActivationPolicyRegular)


def _should_replace(existing: RunningAppInfo, candidate: RunningAppInfo) -> bool:
    if candidate.is_active != existing.is_active:
        return candidate.is_active
    return candidate.pid < existing.pid


def discover_running_apps(
    *,
    running_apps_provider: Callable[[], Sequence[object]] | None = None,
    regular_activation_policy: int | None = None,
    exclude_bundle_ids: Collection[str] = frozenset(),
) -> list[RunningAppInfo]:
    """Return deduplicated, sorted user-facing macOS apps and Chrome PWAs."""
    apps = (
        running_apps_provider()
        if running_apps_provider is not None
        else _default_running_apps_provider()
    )
    target_policy = (
        regular_activation_policy
        if regular_activation_policy is not None
        else _default_regular_activation_policy()
    )
    excluded = frozenset(exclude_bundle_ids)

    by_bundle_id: dict[str, RunningAppInfo] = {}
    for app in apps:
        if bool(app.isTerminated()):
            continue
        if app.activationPolicy() != target_policy:
            continue

        raw_bundle_id = app.bundleIdentifier()
        if not isinstance(raw_bundle_id, str):
            continue
        bundle_id = raw_bundle_id.strip()
        if not bundle_id or bundle_id in excluded:
            continue

        raw_name = app.localizedName()
        display_name = (
            raw_name.strip()
            if isinstance(raw_name, str) and raw_name.strip()
            else bundle_id
        )
        candidate = RunningAppInfo(
            bundle_id=bundle_id,
            display_name=display_name,
            pid=int(app.processIdentifier()),
            target_type=classify_app_target_type(bundle_id),
            is_active=bool(app.isActive()),
        )

        existing = by_bundle_id.get(bundle_id)
        if existing is None or _should_replace(existing, candidate):
            by_bundle_id[bundle_id] = candidate

    return sorted(
        by_bundle_id.values(),
        key=lambda item: (item.display_name.casefold(), item.bundle_id),
    )


def format_running_apps(apps: Sequence[RunningAppInfo]) -> str:
    """Format discovered apps and Chrome PWAs into grouped CLI output."""
    regular_apps = [app for app in apps if app.target_type == RuleTargetType.APP]
    pwas = [app for app in apps if app.target_type == RuleTargetType.PWA]

    lines: list[str] = ["LockIn Running Apps & Chrome PWAs"]
    for heading, group in (("Apps", regular_apps), ("Chrome PWAs", pwas)):
        lines.append(f"\n{heading} ({len(group)}):")
        if not group:
            lines.append("  (none)")
            continue
        for app in group:
            active_marker = " [active]" if app.is_active else ""
            lines.append(
                f"  - {app.display_name} ({app.bundle_id}) "
                f"[{app.target_type.value}]{active_marker}"
            )
    return "\n".join(lines)


def main() -> int:
    apps = discover_running_apps()
    print(format_running_apps(apps))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
