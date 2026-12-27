# Architecture and data

## User journey

**Core Journey (Focus Session + Emergency Pass):**
A macOS developer/student wanting an uninterrupted 60-minute coding block $\rightarrow$ selects allowed apps/PWAs (VS Code, ChatGPT) and open browser tabs (LeetCode), sets a 60-minute timer, and clicks **Start Focus** $\rightarrow$ app validates macOS permissions, saves the locked session, and displays the active countdown in the menu bar $\rightarrow$ during the session, unallowed apps/tabs are hidden or switched away in $< 1$ second; if an urgent email arrives, the user triggers a **5-minute Emergency Pass** (capped at 2 per session), handles the email without chaining into new unrestricted tabs, and is automatically returned to VS Code when the 5-minute timer expires (with all tabs/drafts preserved, never force-closed).

**Failure cases in this journey:**
* **Missing macOS Accessibility or Automation permission:** App blocks session start and opens a guided System Settings prompt instead of failing silently.
* **Empty allowlist or invalid duration ($\le 0$ min):** Inline validation error appears; selections stay intact and no session record is created.
* **Emergency pass cap reached (2/2 used):** "Emergency Pass" button is disabled with a clear message showing `0 passes left`.
* **Local rule false alarm on a redirected tab:** User can trigger a friction-gated override (30-second countdown + mandatory 1-line reason); cancelling or leaving the reason blank denies the extension.

---

## Request path

*Example traced in both directions: **Triggering a 5-Minute Emergency Pass (F02)** inside the local macOS desktop app (UI layer $\rightarrow$ Local Controller $\rightarrow$ SQLite storage).*

1. **Client (Menu Bar / Popover UI):**
   * **Screen & Inputs:** Active Session Popover; user selects a target (e.g., Gmail — capturing both its `domain` and PWA `bundle_id` if installed) and clicks **Use 5-Min Pass**, generating a unique `request_id` (UUID) for the click.
   * **Pending state:** Button disables and displays `"Unlocking for 5:00…"` while waiting for the controller to confirm the write and update the enforcer.
   * **Error state:** If denied or failed, the UI re-enables the button (unless cap is reached) and displays an inline banner (e.g., *"No passes remaining"* or *"Could not activate pass — try again"*).

2. **API / Local Controller (In-Process Service):**
   * **Action / Path:** Local controller call `POST /sessions/{session_id}/passes` (or direct in-process `SessionController.activate_pass(session_id, target_type, target_value, request_id)`).
   * **Identity & Permissions:** Single authenticated local macOS user; verifies that macOS Accessibility (`NSWorkspace`) and Browser Automation (AppleScript) permissions are still active.
   * **Validation:** Confirms the session status is `ACTIVE`, checks `passes_used < max_passes` (default `2`), rejects chaining if another pass is currently active, and verifies `target_value` is non-empty.

3. **Storage (Local SQLite at `~/Library/Application Support/<AppName>/focus.db`):**
   * **Reads:** Reads the active row from `focus_sessions` and checks `emergency_passes` for an existing `request_id` (idempotency check).
   * **Writes & Consistency Rule:** Runs inside a **single atomic transaction** — inserts the new row into `emergency_passes` (with `expires_at = now + 300s`), increments `focus_sessions.passes_used` by 1, and writes an entry to `session_events`. If any write fails, the entire transaction rolls back so no orphan pass or wrong pass count is ever saved.

4. **Response:**
   * **Success:** Controller updates the in-memory `AppEnforcer` and `TabEnforcer` allowlists immediately, starts the 5-minute countdown timer, and returns `{ pass_id, expires_at, passes_remaining }` so the UI shows the live `5:00` badge.
   * **Failure:** If validation fails (e.g., cap reached), returns a `409 Conflict` / structured error without touching storage. If SQLite fails to write, rolls back and returns a retryable error without unlocking the app/tab.
   * **Retry Behaviour (Idempotency):** If the user double-clicks or the UI retries after a freeze using the same `request_id`, the controller detects the unique `(session_id, request_id)` constraint and returns the already-created pass instead of consuming a second pass.

---

## Data model

| Entity | Primary key | Foreign keys | Constraints |
| :--- | :--- | :--- | :--- |
| **`focus_sessions`** | `session_id` (UUID) | — | `status` (`ACTIVE`, `COMPLETED`, `OVERRIDDEN`), `duration_sec > 0`, `started_at` (required), `ends_at` (required), `max_passes` (default `2`), `passes_used` (default `0`, `<= max_passes`), `override_reason` (optional / nullable). |
| **`allowlist_rules`** | `rule_id` (UUID) | `session_id` $\rightarrow$ `focus_sessions.session_id` | `target_type` (`APP`, `PWA`, `TAB_URL`, `DOMAIN`), `target_value` (required; bundle ID or URL/domain), `display_name` (required). Unique on `(session_id, target_type, target_value)`. |
| **`emergency_passes`** | `pass_id` (UUID) | `session_id` $\rightarrow$ `focus_sessions.session_id` | `request_id` (required), `target_domain` (optional), `target_bundle_id` (optional; at least one of domain/bundle_id required), `started_at` (required), `expires_at` (required), `status` (`ACTIVE`, `EXPIRED`, `EXTENDED`), `override_reason` (optional). Unique on `(session_id, request_id)`. |
| **`session_events`** | `event_id` (UUID) | `session_id` $\rightarrow$ `focus_sessions.session_id` | `event_type` (`BLOCKED_APP`, `BLOCKED_TAB`, `PASS_STARTED`, `PASS_EXPIRED`, `REDIRECT_TIMED`, `OVERRIDE_USED`), `target_label` (required, domain or app name only), `created_at` (required). |

### Relationships, concurrency, and governance rules

* **One-to-many relationships:**
  * One `focus_session` has **many** `allowlist_rules` (at least 1 required to start).
  * One `focus_session` has **many** `emergency_passes` (capped at `max_passes`, default 2).
  * One `focus_session` has **many** `session_events` (audit log of blocks, passes, and overrides).
* **Simultaneous updates (Race conditions):**
  * The `NSWorkspace` event listener (app switches), the 0.5–1s AppleScript tab poller, and UI button clicks can fire concurrently.
  * All state mutations go through a single serialised controller lock / SQLite write transaction (`BEGIN IMMEDIATE`) so two rapid clicks on **Use 5-Min Pass** cannot both read `passes_used = 1` and grant 3 passes.
* **Atomic transaction example (Unit of work):**
  * When an emergency pass expires, the controller updates `emergency_passes.status = 'EXPIRED'` and inserts a `PASS_EXPIRED` row into `session_events` in **one transaction** before signalling the enforcer to hide the app/switch the tab.
* **Deletion rule:**
  * Deleting an old completed `focus_session` cascades to delete its child `allowlist_rules`, `emergency_passes`, and `session_events`. An `ACTIVE` session cannot be deleted—it must first transition to `COMPLETED` or `OVERRIDDEN`.
* **Privacy rule:**
  * All tables live strictly in a local SQLite file with `0600` (owner-only) permissions; **0 bytes** leave the machine. `session_events` stores only app names or base domains (e.g., `mail.google.com`, `youtube.com`)—never full email subjects, query strings, or page contents. Logs older than 30 days are auto-purged locally.