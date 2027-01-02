# Progress log

Add the newest entry first. Keep planned work separate from completed work.

## 2 January 2027 — M3.3: Lightweight active-tab poller

- Completed: Extended `lockin/tab_enforcer.py` (preserving M3.2 APIs) with single-tab `GET_ACTIVE_CHROME_TAB_SCRIPT` (reads only `active tab` of `front window` with `\x1f` separators, no tab loop), `parse_active_tab_output()`, `get_active_tab()`, UTC-and-duration-validated frozen `ActiveTabEvent`, lazy `_default_chrome_frontmost_probe()`, `ActiveTabPoller` (skips `osascript` when Chrome is not frontmost, resets dedup state on background/0-windows/errors, deduplicates by `(window_index, tab_index, url)` when `emit_unchanged=False`, routes errors to `on_error`, idempotent daemon thread using `threading.Event.wait()`, `is_running`, context manager), `format_active_tab_event()`, and optional `--poll [SECONDS]` / `--interval SECONDS` CLI flags. Expanded `tests/test_tab_enforcer.py` with 6 mocked pure-Python unit tests (52 total in file). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 168 items`, `168 passed in 0.22s` on Python 3.12.12 / pytest 9.2.0 — 52 in `tests/test_tab_enforcer.py`, 20 in `tests/test_applescript.py`, 21 in `tests/test_app_enforcer.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 15 in `tests/test_permissions.py`, 8 in `tests/test_storage.py`). Privacy-safe live single-tab benchmark (`get_active_tab()` x5; no titles/URLs recorded): `min=163.6 ms, avg=175.6 ms, max=211.3 ms` (`samples_ms=211.3, 173.0, 163.6, 164.3, 166.0`, `has_tab=5/5, internal=0/5`) vs. `581.0 ms` full-list baseline in M3.2 (~3.3× faster). `.venv/bin/python -m lockin.tab_enforcer --poll 0.5 --interval 0.5` exited with code `0`.
- Still untested: Tab redirection (`M3.4`), `SessionController` `BLOCKED_TAB` enforcement wiring (`M3.5`), sustained 60-minute CPU benchmark (`N02`), redirect timers and local rule checker (`M4`), `rumps` menu bar UI (`M5`), and live M2 `--enforce`.
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before running manual live M2 `--enforce` tests. Owner: Project maintainer.
- Next action: `M3.4: Implement safe non-destructive tab redirector in lockin/tab_enforcer.py`. Owner: Project maintainer.
- Related decisions: D02, D06.

## 2 January 2027 — M3.2: Open Chrome tabs discovery and domain normaliser

- Completed: Created `lockin/tab_enforcer.py` with pure `urllib.parse` helpers (`normalize_domain()`, `extract_domain()`, `normalize_tab_url()`), validated frozen `ChromeTabInfo` (`window_index`/`tab_index >= 1`, `to_rule_input()` for `DOMAIN`/`TAB_URL`), read-only `LIST_CHROME_TABS_SCRIPT` using ASCII `\x1f`/`\x1e` delimiters, pure `parse_chrome_tabs_output()`, `discover_open_tabs()`, `format_open_tabs()`, and read-only `python -m lockin.tab_enforcer` CLI entrypoint. Added `tests/test_tab_enforcer.py` with 46 mocked unit tests (no real `osascript` spawned). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -q` passed with exit code `0` (`162 passed in 0.17s` on Python 3.12.12 / pytest 9.2.0 — 46 in `tests/test_tab_enforcer.py`, 20 in `tests/test_applescript.py`, 21 in `tests/test_app_enforcer.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 15 in `tests/test_permissions.py`, 8 in `tests/test_storage.py`). Live smoke test (generic counts only; no personal titles/URLs recorded): `discover_open_tabs()` succeeded with `windows=2, tabs=13, active=1, internal=0, elapsed=581.0 ms`; `.venv/bin/python -m lockin.tab_enforcer` exited with code `0`.
- Still untested: Active-tab polling (`M3.3`), sustained `osascript` CPU overhead over a 60-minute session (`N02`), tab redirection (`M3.4`), `SessionController` `BLOCKED_TAB` enforcement wiring (`M3.5`), redirect timers and local rule checker (`M4`), `rumps` menu bar UI (`M5`), and live M2 `--enforce`.
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before running manual live M2 `--enforce` tests. Owner: Project maintainer.
- Next action: `M3.3: Implement lightweight active-tab poller in lockin/tab_enforcer.py`. Owner: Project maintainer.
- Related decisions: D02, D06.

## 31 December 2026 — M3.1: Safe osascript runner wrapper

- Completed: Created `lockin/applescript.py` with structured exceptions inheriting from `LockInError` (`AppleScriptError`, `AppleScriptTimeoutError`, `AppleScriptPermissionError`, `ChromeNotRunningError`), frozen `AppleScriptResult`, `AppleScriptRunner` (validated finite positive timeouts, stdin-based `["osascript", "-", *args]` execution with no argument interpolation, lazy `AppKit.NSWorkspace` running-Chrome guard using `CHROME_BUNDLE_ID` from `lockin.permissions`, clean mapping of timeouts, `OSError`, `-1743`/auth errors, `-600`/`isn't running` errors, and generic non-zero exits), and read-only `python -m lockin.applescript` smoke entrypoint (`probe_chrome_windows()`). Added `tests/test_applescript.py` with 20 mocked unit tests (no real `osascript` spawned). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 116 items`, `116 passed in 0.20s` on Python 3.12.12 / pytest 9.2.0 — 20 in `tests/test_applescript.py`, 21 in `tests/test_app_enforcer.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 15 in `tests/test_permissions.py`, 8 in `tests/test_storage.py`). Live smoke test `.venv/bin/python -m lockin.applescript` exited with code `0` (`Google Chrome windows: 3 (149.7 ms)`).
- Still untested: Chrome tab discovery and polling (`M3.2`–`M3.3`), tab redirection (`M3.4`), sustained `osascript` CPU overhead over a 60-minute session (`N02`), redirect timers and local rule checker (`M4`), `rumps` menu bar UI (`M5`), and live M2 `--enforce`.
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before running manual live M2 `--enforce` tests. Owner: Project maintainer.
- Next action: `M3.2: Implement Chrome tab discovery and domain normaliser in lockin/tab_enforcer.py`. Owner: Project maintainer.
- Related decisions: D02, D06.

## 31 December 2026 — M2.5: AppEnforcer wired to SessionController and BLOCKED_APP logging (Milestone 2 complete)

- Completed: Extended `lockin/app_enforcer.py` (preserving M2.2–M2.4 APIs) with `CHROME_BUNDLE_ID` imported from `lockin.permissions`, pure helper `derive_allowed_bundle_ids()` (handles `APP`/`PWA`, auto-adds `com.google.Chrome` for `TAB_URL`/`DOMAIN` rules and active/extended `target_domain` passes, adds `target_bundle_id` for active/extended passes, ignores `EXPIRED` passes), optional `on_activate_with_ns_app` callback on `ForegroundAppListener`, `AppEnforcer` coordinating `SessionController` + `ForegroundAppListener` + `AppFocusGuard` (validated/idempotent `start()`, conflict check when already running on another session, `refresh_allowlist()`, safe `BLOCKED_APP` logging only for `HIDDEN` decisions, error-safe DB/callback handling, idempotent `stop()`, context manager), and opt-in `--enforce --allow BUNDLE_ID [--seconds N]` CLI mode using a temporary SQLite DB. Expanded `tests/test_app_enforcer.py` with 4 SQLite-backed integration tests (21 total in file). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 96 items`, `96 passed in 0.17s` on Python 3.12.12 / pytest 9.2.0 — 21 in `tests/test_app_enforcer.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 15 in `tests/test_permissions.py`, 8 in `tests/test_storage.py`). `--enforce` was not executed during automated verification.
- Still untested: Manual live macOS `--enforce` test (pending Accessibility toggle), Google Chrome AppleScript tab poller (`M3`), `osascript` CPU overhead (`N02`), redirect timers and local rule checker (`M4`), and `rumps` menu bar UI (`M5`).
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before running manual live `--enforce` tests. Owner: Project maintainer.
- Next action: `M3.1: Implement safe osascript runner wrapper in lockin/applescript.py`. Owner: Project maintainer.
- Related decisions: D01, D05, D06.

## 31 December 2026 — M2.4: Non-destructive app hiding and focus snap-back

- Completed: Extended `lockin/app_enforcer.py` (preserving M2.2/M2.3 APIs and non-destructive CLI behavior) with `EnforcementDecision` (`ALLOWED`, `HIDDEN`, `IGNORED`), frozen `AppEnforcementResult`, bundle-ID normalization, lazy `AppKit.NSApplicationActivateIgnoringOtherApps` helper, and `AppFocusGuard` (validates non-empty `allowed_bundle_ids` on init and `update_allowed_bundle_ids()`, clears stale `last_allowed_bundle_id` when removed, ignores `self_bundle_ids`, calls only `hide()` — never `terminate()`/`forceTerminate()` — snaps back via `activateWithOptions_()` preferring `last_allowed_bundle_id` then deterministic running allowed app, catches macOS/provider errors safely, and records `latency_ms`). Expanded `tests/test_app_enforcer.py` with 6 stubbed unit tests (17 total in file). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 92 items`, `92 passed in 0.16s` on Python 3.12.12 / pytest 9.2.0 — 17 in `tests/test_app_enforcer.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 15 in `tests/test_permissions.py`, 8 in `tests/test_storage.py`).
- Still untested: Live macOS `hide()`/`activateWithOptions_()` behavior, `SessionController` enforcement wiring and `BLOCKED_APP` SQLite logging, Google Chrome AppleScript tab polling, `osascript` CPU overhead (`N02`), and `rumps` menu bar UI do not exist yet.
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) for live macOS hiding/snap-back verification. Owner: Project maintainer.
- Next action: `M2.5: Wire AppEnforcer to SessionController and log BLOCKED_APP events`. Owner: Project maintainer.
- Related decisions: D01, D06.

## 30 December 2026 — M2.3: Foreground app-switch listener

- Completed: Extended `lockin/app_enforcer.py` by extracting `running_app_from_ns_app()` (reused by `discover_running_apps()`), adding UTC-validated frozen `AppActivationEvent`, implementing `ForegroundAppListener` (lazy `AppKit` imports, PyObjC `addObserverForName_object_queue_usingBlock_` observer, idempotent `start()`/`stop()`, `is_running`, context manager, safe `handle_notification()` ignoring missing `userInfo`/keys/non-regular/terminated/blank/excluded apps), `format_activation_event()`, and optional `--watch [SECONDS]` CLI mode running `NSRunLoop` in `0.1s` intervals with clean Ctrl+C/timeout teardown. Expanded `tests/test_app_enforcer.py` with 4 new pure-Python stubbed unit tests (11 total in file). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 86 items`, `86 passed in 0.19s` on Python 3.12.12 / pytest 9.2.0 — 11 in `tests/test_app_enforcer.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 15 in `tests/test_permissions.py`, 8 in `tests/test_storage.py`). Live smoke test `.venv/bin/python -m lockin.app_enforcer --watch 2` exited with code `0`, captured 1 live foreground activation event, and stopped cleanly.
- Still untested: Live Chrome PWA switch observation and extended Cmd+Tab sequence testing, non-destructive `app.hide()` focus snap-back, `SessionController` enforcement/`BLOCKED_APP` logging, Google Chrome AppleScript tab polling, `osascript` CPU overhead (`N02`), and `rumps` menu bar UI do not exist yet.
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before testing live hiding/snap-back in M2.4. Owner: Project maintainer.
- Next action: `M2.4: Implement non-destructive app.hide() and snap-back in lockin/app_enforcer.py`. Owner: Project maintainer.
- Related decisions: D01, D06.

## 30 December 2026 — M2.2: Running apps and Chrome PWA discovery

- Completed: Created `lockin/app_enforcer.py` with `CHROME_PWA_BUNDLE_PREFIX`, frozen `RunningAppInfo` (`to_rule_input()`), `classify_app_target_type()`, `discover_running_apps()` (injectable provider, lazy `AppKit.NSWorkspace` / `NSApplicationActivationPolicyRegular` access, excludes terminated/non-regular/blank/excluded apps, falls back to `bundle_id` for blank localized names, deduplicates preferring active then lowest `pid`, sorts case-insensitively), `format_running_apps()`, and `python -m lockin.app_enforcer` CLI summary. Added `tests/test_app_enforcer.py` with 7 stub-based unit tests. Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 82 items`, `82 passed in 0.15s` on Python 3.12.12 / pytest 9.2.0 — 7 in `tests/test_app_enforcer.py`, 15 in `tests/test_permissions.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 8 in `tests/test_storage.py`). Live smoke test `.venv/bin/python -m lockin.app_enforcer` exited with code `0` (detected 4 regular apps and 2 Chrome PWAs, with 1 active marker).
- Still untested: Foreground app-switch listener (`NSWorkspaceDidActivateApplicationNotification`), non-destructive `app.hide()` snap-back, Accessibility live enforcement verification, `SessionController` enforcer wiring, Google Chrome AppleScript tab poller, `osascript` CPU overhead (`N02`), and `rumps` menu bar UI do not exist yet.
- Blocker: Accessibility permission was `DENIED` in M2.1 for the host terminal/Python process — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before testing live hiding/snap-back in M2.4. Owner: Project maintainer.
- Next action: `M2.3: Implement NSWorkspaceDidActivateApplicationNotification listener in lockin/app_enforcer.py`. Owner: Project maintainer.
- Related decisions: D01, D06.

## 30 December 2026 — M2.1: macOS Accessibility and Chrome Automation permission checker

- Completed: Created `lockin/permissions.py` with `PermissionState` (`GRANTED`, `DENIED`, `UNKNOWN`), frozen `PermissionCheckResult` and `PermissionReport` (`all_granted`, `missing`), allowlisted macOS System Settings deep-link constants (`ACCESSIBILITY_SETTINGS_URL`, `AUTOMATION_SETTINGS_URL`), `PermissionChecker` (injectable probes/runners; `ctypes` `AXIsProcessTrusted()` for Accessibility; `NSWorkspace.sharedWorkspace().runningApplications()` guard + 2s read-only `osascript` window-count probe for Chrome Automation so closed Chrome is never launched; allowlisted `open_settings`), and `python -m lockin.permissions` CLI summary. Added `tests/test_permissions.py` with 15 mocked unit tests (no real `osascript`, `open`, or system popups spawned). Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 75 items`, `75 passed in 0.16s` on Python 3.12.12 / pytest 9.2.0 — 15 in `tests/test_permissions.py`, 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 8 in `tests/test_storage.py`). Live smoke test `.venv/bin/python -m lockin.permissions` exited with code `1` (`Accessibility: DENIED`, `Chrome Automation: GRANTED`, `Overall: 1 missing`).
- Still untested: `NSWorkspace` running-app/PWA discovery and activation listener, non-destructive app hiding, Google Chrome AppleScript tab poller, `osascript` CPU overhead (`N02`), redirect-link tracking, local rule checker, and `rumps` menu bar UI do not exist yet. `open_settings()` has only been tested with a mocked runner (not invoked live to avoid opening System Settings unprompted).
- Blocker: Accessibility permission is currently `DENIED` for the host terminal/Python process on this Mac — enable it in System Settings → Privacy & Security → Accessibility (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility`) before testing Accessibility-gated actions. Chrome Automation is `GRANTED`. Owner: Project maintainer.
- Next action: `M2.2: Implement running app and Chrome PWA discovery in lockin/app_enforcer.py`. Owner: Project maintainer.
- Related decisions: D01, D02, D06.

## 28 December 2026 — M1.5: Atomic Emergency Pass, idempotency, and concurrency tests (Milestone 1 complete)

- Completed: Extended `lockin/controller.py` with frozen `PassActivationResult` and Emergency Pass lifecycle methods: `activate_emergency_pass` (upfront target/request_id/duration validation, `BEGIN IMMEDIATE` idempotency check before active/no-chaining/cap checks with target-mismatch `ConflictError`, atomic pass insert + `passes_used` increment + privacy-safe `PASS_STARTED` event), `get_active_pass`, `list_session_passes`, `expire_emergency_pass` (atomic `EXPIRED` update + `PASS_EXPIRED` event), and `extend_emergency_pass` (extends `expires_at`, marks `EXTENDED`, preserves prior reason when omitted, logs privacy-safe `OVERRIDE_USED` when `override_reason` is non-empty). Updated `end_session` to atomically expire any `ACTIVE`/`EXTENDED` pass and log `PASS_EXPIRED`. Expanded `tests/test_controller.py` with 7 new tests including a `threading.Barrier(2)` concurrent pass activation race test. Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 60 items`, `60 passed in 0.16s` on Python 3.12.12 / pytest 9.2.0 — 16 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 8 in `tests/test_storage.py`).
- Still untested: macOS Accessibility/`NSWorkspace` app enforcer, Google Chrome AppleScript tab poller, `osascript` CPU overhead (`N02`), redirect-link tracking, local domain/title rule checker, and `rumps` menu bar UI do not exist yet.
- Blocker: None.
- Next action: `M2.1: Implement macOS permission checker in lockin/permissions.py`. Owner: Project maintainer.
- Related decisions: D05, D06.

## 28 December 2026 — M1.4: Core session lifecycle controller and tests

- Completed: Created `lockin/controller.py` with frozen `AllowlistRuleInput` and `SessionController(db, clock=None)` implementing `start_session`, `get_active_session`, `get_session`, `get_session_rules`, `end_session`, `delete_session`, `log_event`, and `list_session_events`. Uses `db.read_connection()` for reads, `db.write_transaction()` (`BEGIN IMMEDIATE`) for atomic writes, model validation via `FocusSession`/`AllowlistRule`/`SessionEvent`, fixed-microsecond UTC ISO-8601 timestamps, atomic `OVERRIDE_USED` logging on `OVERRIDDEN` session end (with privacy-safe `target_label="session_override"`), and `ON DELETE CASCADE` on non-`ACTIVE` deletion. Added `tests/test_controller.py` covering all M1.4 success, validation, conflict, cascade, event ordering, and `NotFoundError` paths. Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 53 items`, `53 passed in 0.18s` on Python 3.12.12 / pytest 9.2.0 — 9 in `tests/test_controller.py`, 36 in `tests/test_models.py`, 8 in `tests/test_storage.py`).
- Still untested: Emergency Pass activation and expiry, request-ID idempotency, multi-thread concurrency under rapid clicks, macOS `NSWorkspace`/AppleScript enforcers, `osascript` CPU overhead (`N02`), and menu bar UI do not exist yet.
- Blocker: None.
- Next action: `M1.5: Implement atomic Emergency Pass methods and concurrency tests in lockin/controller.py`. Owner: Project maintainer.
- Related decisions: D05, D06.

## 27 December 2026 — M1.3: SQLite storage layer and schema tests

- Completed: Created `lockin/storage.py` with `default_db_path()` (`~/Library/Application Support/LockIn/focus.db`), owner-only permission enforcement (`0700` parent directory, `0600` database and `-wal`/`-shm` sidecars), and the `Database` class (`isolation_level=None`, `sqlite3.Row`, `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, `PRAGMA busy_timeout = 5000`, atomic `initialize()` creating all 4 tables and 7 indexes, read-only `read_connection()`, `BEGIN IMMEDIATE` `write_transaction()`, and `purge_old_events()`). Added `tests/test_storage.py` covering default path, schema/PRAGMAs, read-only connection, `0700`/`0600` permissions, foreign keys and cascading deletes, DB-level `CHECK`/`UNIQUE` constraints, atomic rollback, and 30-day event purging. Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 44 items`, `44 passed in 0.04s` on Python 3.12.12 / pytest 9.2.0 — 36 in `tests/test_models.py` and 8 in `tests/test_storage.py`).
- Still untested: `SessionController` business logic, concurrent pass activation and idempotency flows, macOS Accessibility/AppleScript enforcers, `osascript` CPU overhead (`N02`), and menu bar UI do not exist yet.
- Blocker: None.
- Next action: `M1.4: Implement core session lifecycle in lockin/controller.py`. Owner: Project maintainer.
- Related decisions: D05, D06.

## 27 December 2026 — M1.2: Core data models and validation tests

- Completed: Created `lockin/models.py` with `StrEnum` types (`SessionStatus`, `RuleTargetType`, `PassStatus`, `EventType`), constants (`MAX_EMERGENCY_PASSES = 2`, `PASS_DURATION_SEC = 300`), domain exceptions (`LockInError`, `ValidationError`, `ConflictError`, `NotFoundError`), and validated UTC-aware `@dataclass` models (`FocusSession`, `AllowlistRule`, `EmergencyPass`, `SessionEvent`) matching `docs/ARCHITECTURE.md`. Added `tests/test_models.py` covering valid construction, enum values, exception hierarchy, string normalization, and `ValidationError` invariants. Updated `AI_CONTEXT.md`.
- Evidence: `.venv/bin/pytest -v` passed with exit code `0` (`collected 36 items`, `36 passed in 0.02s` on Python 3.12.12 / pytest 9.2.0).
- Still untested: SQLite persistence and schema constraints, controller concurrency/idempotency, macOS Accessibility/AppleScript enforcers, `osascript` CPU overhead (`N02`), and menu bar UI do not exist yet.
- Blocker: None.
- Next action: `M1.3: Implement SQLite schema and connection manager in lockin/storage.py`. Owner: Project maintainer.
- Related decisions: D05, D06.

## 27 December 2026 — M1.1: Project scaffold and v1 stack locked

- Completed: Created `.gitignore`, `pyproject.toml`, and empty package markers (`lockin/__init__.py`, `tests/__init__.py`). Set up `.venv` with Python 3.12.12 (`/opt/homebrew/bin/python3.12`), installed `lockin` in editable mode with dev dependencies (`pyobjc-framework-Cocoa==13.1`, `rumps==0.4.0`, `pytest==9.2.0`), and locked v1 to Python (`pyobjc-framework-Cocoa` + `rumps` + stdlib `sqlite3`) and Google Chrome (`D06`). Updated `docs/DECISIONS.md`, `docs/TECH_STACK.md`, `AI_CONTEXT.md`, and `AGENTS.md`.
- Evidence: `.venv/bin/pip install -e ".[dev]"` succeeded (`Successfully installed iniconfig-2.3.1 lockin-0.1.0 packaging-26.4 pluggy-1.7.0 pygments-2.21.1 pyobjc-core-13.1 pyobjc-framework-Cocoa-13.1 pytest-9.2.0 rumps-0.4.0`); `.venv/bin/pytest` exited with code `5` (`platform darwin -- Python 3.12.12, pytest-9.2.0, pluggy-1.7.0`, `rootdir: /Users/nithyarajmudhaliyar2007gmail.com/LockIn`, `configfile: pyproject.toml`, `testpaths: tests`, `collected 0 items`, `no tests ran in 0.00s`).
- Still untested: No application logic, models, SQLite storage, controllers, enforcers, UI, or tests exist yet. Accessibility/AppleScript checks, `osascript` CPU usage (`N02`), and concurrent Emergency Pass handling remain untested.
- Blocker: None.
- Next action: `M1.2: Implement dataclasses and enums in lockin/models.py`. Owner: Project maintainer.
- Related decisions: D06 (builds on D01, D02, D05).

## 26 December 2026 — Core planning documents drafted

- Completed: Defined the v1 macOS allowlist scope, drafted functional and quality requirements (F01–F04, N01–N04), mapped the request path and SQLite data model, set engineering practices, and logged five core architecture decisions (D01–D05).
- Evidence: `docs/REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, `docs/BEST_PRACTICES.md`, and `docs/DECISIONS.md`.
- Still untested: No application code, unit tests, or macOS Accessibility/AppleScript checks exist yet. Concurrent Emergency Pass clicks and PWA-to-browser link redirects are designed on paper only.
- Blocker: Need to finalise the v1 desktop stack (Python with `pyobjc`/`rumps` vs. Swift/SwiftUI) and pick the single v1 browser to support first (Chrome vs. Safari). Owner: Project maintainer.
- Next action: Draft `docs/TECH_STACK.md` with a weighted comparison matrix to lock in the stack and browser, then finish `docs/ROADMAP.md` and the three root files before making the first local Git commit. Owner: Project maintainer.
- Related decisions: D01, D02, D03, D04, D05.
