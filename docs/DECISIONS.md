# Decision log

## D01 — Single macOS desktop app instead of a website or browser extension
- **Date and owner:** 26 December 2026, Solo Developer
- **Status:** Accepted
- **Context:** Requirement F01 requires controlling both native macOS apps/PWAs and browser tabs from one unified interface with a ₹0 budget.
- **Alternatives:** (1) Web application; (2) Chrome/Safari browser extension only; (3) Split architecture (local daemon + browser extension).
- **Choice and reason:** Build a single local macOS desktop app. Websites cannot inspect other tabs or hide OS apps due to browser sandboxing; browser extensions cannot control desktop apps or installed PWAs; a single desktop app avoids multi-component sync complexity for v1.
- **Consequences:** *Benefit:* One codebase, unified picker UI, and ₹0 cost. *Cost:* macOS-only for v1, and users must grant macOS Accessibility and Automation permissions.
- **Revisit when:** Cross-platform support (Windows/Linux) or Firefox tab control becomes a v2 requirement.

## D02 — AppleScript tab inspection (Chrome/Safari) over a local HTTP/HTTPS proxy
- **Date and owner:** 26 December 2026, Solo Developer
- **Status:** Accepted
- **Context:** Requirements F01 and F03 require detecting already-open distracting tabs, inspecting active tab URLs, and switching back to allowed tabs within $< 1$ second.
- **Alternatives:** (1) Local HTTP/HTTPS proxy (blocks domains across all browsers including Firefox); (2) Browser extension communicating with a local daemon.
- **Choice and reason:** Use macOS AppleScript (`osascript` / `NSAppleScript`) for one supported browser (Chrome or Safari) in v1. A local proxy cannot see or switch already-open tabs and requires installing a local MITM certificate for HTTPS URL inspection.
- **Consequences:** *Benefit:* Clean tab-level and URL-level enforcement without certificates or extensions. *Cost:* Firefox and Zen browsers are unsupported in v1 because they do not expose tab URLs via AppleScript.
- **Revisit when:** Firefox support is prioritized for v2 or a macOS/Chrome update breaks AppleScript tab access.

## D03 — Local rule list + 30-second friction override instead of an LLM classifier for v1
- **Date and owner:** 26 December 2026, Solo Developer
- **Status:** Accepted
- **Context:** Requirement F04 and N03 require blocking timer extensions on off-topic redirects while keeping browsing data 100% offline, resource usage under 150 MB RAM, and total cost at ₹0.
- **Alternatives:** (1) Cloud LLM API (e.g., OpenAI/Gemini); (2) On-device local LLM via Ollama/MLX.
- **Choice and reason:** Start v1 with a lightweight local domain/title rule list paired with a 30-second wait + mandatory 1-line reason for overriding false alarms. Cloud APIs violate privacy (N03) and add ongoing cost; local LLMs exceed the 150 MB RAM budget (N02) and add heavy setup complexity before core blocking is validated.
- **Consequences:** *Benefit:* Zero latency, near-zero RAM/CPU overhead, and 100% offline privacy. *Cost:* Higher chance of false alarms on vague tab titles (e.g., `"Untitled Doc"`), which rely on the 30-second override.
- **Revisit when:** Real-world usage shows users frequently hitting the 30-second override due to ambiguous page titles.

## D04 — Hide/switch away instead of force-closing apps and tabs on expiry
- **Date and owner:** 26 December 2026, Solo Developer
- **Status:** Accepted
- **Context:** Requirements F02 and N04 require returning the user to their work app when a 5-minute Emergency Pass expires without causing data loss.
- **Alternatives:** Force-quitting unallowed apps (`terminate()`) and closing unallowed browser tabs.
- **Choice and reason:** Hide unallowed apps/PWAs (`app.hide()`) and switch the browser back to an allowed tab. Force-closing risks destroying unsaved email drafts or form inputs, which causes user frustration and uninstalls.
- **Consequences:** *Benefit:* Zero unsaved work lost; safe state restoration. *Cost:* Hidden apps remain in memory until the user closes them manually.
- **Revisit when:** Users request an explicit "clean-room" mode that saves and closes tabs into a restorable workspace snapshot.

## D05 — Local SQLite storage with zero cloud backend
- **Date and owner:** 26 December 2026, Solo Developer
- **Status:** Accepted
- **Context:** Architecture requires atomic transactions for session state and emergency pass caps (`passes_used <= max_passes`), strict local privacy (N03), and ₹0 hosting cost.
- **Alternatives:** (1) Plain JSON files; (2) Hosted cloud database (PostgreSQL/Firebase).
- **Choice and reason:** Store all tables in a local SQLite file (`~/Library/Application Support/<AppName>/focus.db`) with `0600` permissions. Unlike JSON files, SQLite supports atomic transactions (`BEGIN IMMEDIATE`) and unique constraints (`request_id`) to prevent race conditions; unlike cloud databases, it is free and keeps 0 bytes on external servers.
- **Consequences:** *Benefit:* Reliable concurrency handling, zero hosting cost, and offline-first privacy. *Cost:* No multi-device sync across macOS and mobile in v1.
- **Revisit when:** Multi-device sync or shared accountability sessions are introduced in v2.

## D06 — Lock v1 to Python (`pyobjc-framework-Cocoa` + `rumps` + stdlib `sqlite3`) and Google Chrome
- **Date and owner:** 27 December 2026, Solo Developer
- **Status:** Accepted
- **Context:** Before starting Milestone 1 implementation, the desktop stack (Python vs. Swift/SwiftUI) and the single supported v1 browser (Google Chrome vs. Safari) needed to be locked in alongside the existing architectural decisions (`D01`, `D02`, `D05`) and the weighted decision matrix in `docs/TECH_STACK.md`.
- **Alternatives:** (1) Swift + SwiftUI for the native macOS app; (2) Safari as the single v1 browser target.
- **Choice and reason:** Lock v1 to **Python (`pyobjc-framework-Cocoa` + `rumps` + stdlib `sqlite3`)** and **Google Chrome**. In the weighted decision matrix (`docs/TECH_STACK.md`), Python (`4.15`) edges out Swift/SwiftUI (`4.05`) on v1 build speed, familiarity, and single-language simplicity while staying ₹0, 100% offline, and backed by stdlib `sqlite3` with no external database dependency. Google Chrome is selected as the single v1 browser because its AppleScript interface exposes tab URLs/titles and active-tab switching directly without browser extensions or MITM certificates (`D02`), keeping v1 tightly scoped to one browser.
- **Consequences:** *Benefit:* Fast MVP iteration in one Python codebase, zero extra database dependencies, and direct tab inspection in Google Chrome. *Cost:* Less native UI polish and a larger runtime footprint than Swift/SwiftUI; Safari, Firefox, and Zen are unsupported in v1 (Safari is deferred post-v1 alongside Firefox and Zen).
- **Revisit when:** `osascript` polling causes CPU usage to exceed the $< 2\%$ target (`N02`), Python packaging creates friction for early testers, a macOS/Chrome update breaks AppleScript tab access, or Safari/Firefox support becomes a v2 priority.
