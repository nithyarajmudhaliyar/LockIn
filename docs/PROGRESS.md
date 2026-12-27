# Progress log

Add the newest entry first. Keep planned work separate from completed work.

## 26 December 2026 — Core planning documents drafted

- Completed: Defined the v1 macOS allowlist scope, drafted functional and quality requirements (F01–F04, N01–N04), mapped the request path and SQLite data model, set engineering practices, and logged five core architecture decisions (D01–D05).
- Evidence: `docs/REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, `docs/BEST_PRACTICES.md`, and `docs/DECISIONS.md`.
- Still untested: No application code, unit tests, or macOS Accessibility/AppleScript checks exist yet. Concurrent Emergency Pass clicks and PWA-to-browser link redirects are designed on paper only.
- Blocker: Need to finalise the v1 desktop stack (Python with `pyobjc`/`rumps` vs. Swift/SwiftUI) and pick the single v1 browser to support first (Chrome vs. Safari). Owner: Project maintainer.
- Next action: Draft `docs/TECH_STACK.md` with a weighted comparison matrix to lock in the stack and browser, then finish `docs/ROADMAP.md` and the three root files before making the first local Git commit. Owner: Project maintainer.
- Related decisions: D01, D02, D03, D04, D05.
