# Requirements

## Problem

**Target User:** Software developers and coding students on macOS who rely on multi-tool workflows (e.g., VS Code, GitHub, LeetCode, Codeforces, and LLMs) and get distracted easily during deep-work sessions.

**Current Workaround:** Using standard blocklist extensions, built-in OS focus modes, or willpower to avoid distracting apps and sites.

**Frequency and Impact:** Happens multiple times per 60-minute study or coding block. Unconscious habit loops (opening YouTube, running random searches, or switching to already-open distracting tabs) break flow state, while rigid third-party blockers either lock users out of genuinely urgent interruptions (like an important email) or get uninstalled out of frustration.

**Observations vs. Assumptions:**

- **Observed:** Users frequently switch to already-open tabs, installed web apps (PWAs), or non-work apps on autopilot; legitimate urgent interruptions (e.g., recruiter or manager emails) occur mid-session and require brief access to non-allowlisted tools.
- **Assumed:** Switching from a blocklist to a strict allowlist with a 5-minute emergency pass will break autopilot habits without causing rage-quits; a local-first rule check paired with a 30-second friction override can handle off-topic redirects without sending private browsing data to the cloud; capping emergency passes prevents users from abusing them as a snooze button.

---

## Functional requirements

### F01: Start a focus session with a unified allowlist

- **F01:** As a developer or coding student, I want to select specific macOS apps, installed web apps (PWAs), and open browser tabs for a fixed timer so that only my chosen work tools are accessible during the session.
- **Given** no active focus session and multiple apps/tabs open, **when** I select my allowed apps/tabs (e.g., VS Code, LeetCode, ChatGPT), set a 60-minute timer, and click Start, **then** the session locks, unallowed apps are hidden when activated, and switching to an unallowed tab immediately redirects me back to an allowed tab.
- **Failure case:** Starting a session with zero allowed apps/tabs or a duration $\le 0$ minutes shows an inline validation error and creates no session; missing macOS Accessibility or Automation permissions displays a guided System Settings prompt instead of silently failing.

### F02: Trigger a 5-minute emergency pass

- **F02:** As a user in an active focus session, I want to open a non-allowlisted app or tab (such as Gmail) for a strict 5-minute window so that I can handle urgent interruptions without cancelling my entire session.
- **Given** an active focus session with remaining emergency passes, **when** I request a 5-minute pass for Gmail (either as a browser tab or an installed PWA), **then** Gmail is temporarily added to the allowlist with a visible 5-minute countdown, and upon expiry it is hidden/switched away (not force-closed, to prevent losing unsaved drafts) and focus returns to my work app.
- **Failure case:** Requesting a pass after hitting the per-session cap (2 passes per 60-minute session) disables the button and shows an inline message stating `0 passes left` for the current session.

### F03: Enforce redirect timers on links opened during an emergency pass

- **F03:** As a user checking an urgent email during an emergency pass, I want any external link I click to also be constrained by a 5-minute timer so that I cannot sneak out of my focus session into a browsing rabbit hole.
- **Given** an active 5-minute emergency pass in Gmail, **when** I click a link that opens a new non-allowlisted browser tab, **then** the new tab is automatically placed under a 5-minute timer and cannot chain into a fresh emergency pass.
- **Failure case:** If the link opens in an unsupported browser (e.g., Firefox, where AppleScript tab inspection is unavailable), the app flags the browser as unmonitored and blocks switching to it rather than allowing an untracked tab.

### F04: Local-first rule check and friction override for timer extensions

- **F04:** As a privacy-conscious user, I want a local-first rule check to evaluate whether a redirected tab is work-related before allowing a timer extension so that I cannot extend time on off-topic pages while keeping my browsing data off external servers.
- **Given** a redirected tab running on a 5-minute timer, **when** I click "Extend Timer," **then** the local rule checker evaluates the tab's domain/title on-device; if it matches my work niche (e.g., a GitHub PR or docs), the extension is granted, and if it is off-topic (e.g., entertainment or social feeds), the extension is blocked and the tab is hidden when the timer expires.
- **Failure case:** If the local rule checker triggers a false alarm on a vague title (e.g., `"Untitled Doc"` or `"Inbox (4)"`), the user must complete a friction-gated override (a 30-second countdown + typing a mandatory 1-line reason) to extend the timer; if they cancel or leave the reason blank, no extension is granted.

---

## Non-functional requirements

- **N01 (Interception Latency):** Unallowed app switches (`NSWorkspace`) and blocked tab switches (AppleScript polling) must be intercepted and redirected in $< 1\text{ second}$ under normal developer workloads (15+ open tabs, 5+ running apps), measured via timestamped event logs comparing focus-change events to hide/switch completion.
- **N02 (Resource Overhead):** Background daemon CPU usage must stay $< 2\%$ and memory usage $< 150\text{ MB}$ during an active 60-minute session on macOS, measured via Activity Monitor / `ps` sampling over a 1-hour run.
- **N03 (Data Privacy):** $0\text{ bytes}$ of tab titles, URLs, or app-usage logs may be transmitted to external servers; verified by running the app offline and inspecting outbound network traffic via Little Snitch or `lsof -i`.
- **N04 (Safe State Restoration):** $0$ unsaved tabs or apps force-killed on timer expiry; all blocked tabs/apps are hidden or switched away so work is preserved.
- **Access:** Single-user local desktop application. Only the authenticated macOS user account can read/write session state, allowlist profiles, and local logs stored in `~/Library/Application Support/<AppName>/focus.db` with `0600` file permissions. During an active locked session, direct UI modification of the allowlist is disabled until the timer ends. Tested by attempting to edit the allowlist mid-session via the UI and verifying file permissions via `ls -la`.

---

## Scope

- **Required for v1:**
  - Single macOS desktop app (menu bar + compact session picker UI) controlling both native apps/PWAs (`NSWorkspace`) and one supported browser (Chrome or Safari via AppleScript).
  - Fixed-timer strict allowlist with automatic hiding/switching of unallowed apps and tabs.
  - 5-minute emergency pass (capped at 2 per session) covering both browser tabs and installed PWAs for the same service.
  - No-chain redirect timer tracking for links opened during an emergency pass.
  - Local-first domain/title rule check for timer extensions, paired with a 30-second friction-gated override for false alarms.
  - Strictly ₹0 cost (100% local, no cloud hosting or paid APIs).

- **Deferred:**
  - **Firefox / Zen browser support:** Deferred because they do not expose tab URLs via AppleScript; requires a separate browser extension or local proxy.
  - **On-device LLM / AI classifier:** Deferred to v2 to stay within the $< 150\text{ MB}$ RAM budget and validate core allowlist mechanics first.
  - **Cross-platform support (Windows, Linux, iOS/Android):** Deferred to keep v1 focused on native macOS APIs and avoid multi-device sync complexity.
  - **Proof-of-Work unlocking (e.g., `git commit` triggers) & social accountability:** Deferred to v2 once core enforcement and emergency pass flows are proven.
