# Project context

- **Users and problem:** Software developers and coding students on macOS who lose focus to unconscious habit loops—opening YouTube, running random searches, or switching to already-open tabs and installed web apps (PWAs)—during deep-work sessions.
- **First release:** A single ₹0, 100% local macOS desktop app (`LockIn`) that enforces a strict allowlist across desktop apps/PWAs and one supported browser, paired with a capped 5-minute Emergency Pass, non-chaining redirect timers, and a local rule check with a 30-second friction override (`F01`–`F04`).
- **Approved technologies:** Python (`pyobjc-framework-Cocoa` + `rumps`) single desktop app ([D01](docs/DECISIONS.md), [D06](docs/DECISIONS.md)), AppleScript (`osascript`) for Google Chrome tab inspection ([D02](docs/DECISIONS.md), [D06](docs/DECISIONS.md)), static local domain/title rules + 30-second override ([D03](docs/DECISIONS.md)), non-destructive hiding/switching ([D04](docs/DECISIONS.md)), and local SQLite via stdlib `sqlite3` (`0600` permissions, 0 bytes sent externally) ([D05](docs/DECISIONS.md), [D06](docs/DECISIONS.md)). Full rationale in [technology choices](docs/TECH_STACK.md).
- **Current task:** Milestone 2 — `M2.3: Foreground app-switch listener (NSWorkspaceDidActivateApplicationNotification) in lockin/app_enforcer.py` (Milestone 1 `M1.1`–`M1.5`, `M2.1`, and `M2.2` are complete).
- **Out of scope:** Safari/Firefox/Zen browser support in v1, on-device LLM/AI classifier, Proof-of-Work unlocking, saved profiles/analytics, and cross-platform/mobile sync.
- **Open question:** *(Resolved: v1 stack and browser locked to Python + Google Chrome in [D06](docs/DECISIONS.md).)* Remaining to verify: whether `osascript` polling of Google Chrome stays under the $< 2\%$ CPU target (`N02`) during a 60-minute session.

Read [progress](docs/PROGRESS.md) and [requirements](docs/REQUIREMENTS.md). Before editing, restate the task and flag missing information. Refresh this brief when priorities change.
