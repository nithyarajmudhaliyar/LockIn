# Engineering practices

- **Naming and modules:** Keep OS enforcement, browser automation, state management, and UI in separate modules with clear responsibilities:
  - `enforcer/app_enforcer.py` (or `AppEnforcer.swift`) for `NSWorkspace` app/PWA hiding.
  - `enforcer/tab_enforcer.py` (or `TabEnforcer.swift`) for Chrome/Safari AppleScript tab inspection.
  - `core/session_controller.py` for session state, emergency pass caps, and atomic SQLite writes.
  - `ui/menubar_popover.py` for the session picker, countdown badge, and error banners.
  - Use `snake_case` for Python modules/functions (or `PascalCase` types and `camelCase` methods if using Swift) and `UPPER_SNAKE_CASE` for constants (e.g., `MAX_EMERGENCY_PASSES = 2`, `PASS_DURATION_SEC = 300`).

- **Validate input and permissions in the controller. Keep sensitive data outside Git:**
  - Never rely only on UI button states to enforce rules. `SessionController` must validate `duration_sec > 0`, non-empty allowlists, `passes_used < max_passes`, and active macOS Accessibility/Automation permissions before starting a session or granting a pass.
  - Keep local SQLite databases (`focus.db`), personal allowlists, and logs in `~/Library/Application Support/<AppName>/` with `0600` permissions—never inside the repository. Add `*.db`, `*.log`, and `.env` to `.gitignore`.

- **Interface states (loading, empty, errors, and retries):**
  - **Loading / Pending:** Disable action buttons (e.g., **Start Focus**, **Use 5-Min Pass**) while SQLite writes and enforcer updates run, showing a brief status label (`"Locking session…"` or `"Unlocking for 5:00…"`).
  - **Empty results:** If no supported browser tabs are open, display `"No open Chrome/Safari tabs detected — you can still allowlist desktop apps"` instead of an empty list.
  - **Errors:** Show actionable inline banners (e.g., a button to open macOS System Settings if Accessibility permission is missing, or `"0 passes left"` when the cap is hit). Never fail silently.
  - **Retries:** Attach a unique `request_id` (UUID) to every Emergency Pass request so double-clicks or UI retries are idempotent and never consume two passes for one action.

- **Requirement-driven testing (success, invalid input, and denied access):**
  - **F01 (Start session):** Test starting with valid apps/tabs (success), starting with 0 selected items or `duration <= 0` (invalid input), and starting without macOS Accessibility permission (denied access).
  - **F02 (5-min emergency pass):** Test activating pass 1 and 2 (success), activating pass 3 after hitting the cap (denied), and verifying unsaved tabs/apps are hidden rather than force-killed on expiry.
  - **F03 (Redirect timer):** Test opening a link from an emergency pass tab (receives 5-min timer) and attempting to chain a fresh pass from a redirected tab (denied).
  - **F04 (Local check & override):** Test extending a work-related tab (allowed), extending an off-topic tab (blocked), and submitting the 30-second override with an empty reason (invalid input).

- **Review staged changes and explain AI-generated code before committing:**
  - Run `git diff --cached` before every commit to verify no local databases, logs, or unintended scope changes (like Firefox or cloud APIs) are staged.
  - Do not commit any AI-generated code unless you can explain what every function does, how it handles failure paths, and why it fits the v1 scope.

## Verification

*No automated lint, test, or build commands are configured yet (project is in the planning stage). Record real commands here once the codebase is initialized.*

**Current pre-code verification checklist:**
- Check that all Markdown links between `README.md`, `AI_CONTEXT.md`, `AGENTS.md`, and `docs/*.md` resolve cleanly.
- Verify that every functional requirement (`F01`–`F04`) in `docs/REQUIREMENTS.md` maps to a data entity and request path in `docs/ARCHITECTURE.md`.
- Confirm that deferred features (Firefox, local LLM, Windows/mobile sync, Proof-of-Work unlocking) do not sneak into v1 tasks.
- Verify `git status` and `git ls-tree -r --name-only HEAD` before finalizing commits.