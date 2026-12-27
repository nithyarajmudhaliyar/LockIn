# Technology choices

| Layer | Requirement | Options | Choice | Trade-off |
| :--- | :--- | :--- | :--- | :--- |
| **Frontend (Desktop UI)** | Menu bar icon, unified app/tab checklist, countdown badge, and inline error/override banners (`F01`, `F02`, `F04`) | Python (`rumps` + PyObjC Cocoa views) vs. Native Swift + SwiftUI | **Python (`rumps` + `pyobjc-framework-Cocoa`)** — accepted v1 (`D06`) | Faster v1 build time and single-language codebase, at the cost of a less polished native UI and larger bundled binary than SwiftUI. |
| **Backend (Controller & Enforcer)** | Event-driven app/PWA hiding (`NSWorkspace`), single-browser tab inspection (AppleScript), and pass-cap validation in $< 1\text{ s}$ (`F01`–`F04`, `N01`) | Python (`pyobjc-framework-Cocoa` + `subprocess`/`osascript`) vs. Swift (`NSWorkspace` + `NSAppleScript`) vs. Local HTTP/HTTPS Proxy | **Python (`pyobjc-framework-Cocoa` + `osascript` for Google Chrome)** — accepted v1 (`D02`, `D06`) | Zero external runtime cost and rapid iteration; however, `osascript` subprocess calls add slight overhead and Safari/Firefox/Zen are unsupported in v1 (`D02`, `D06`). |
| **Database** | Atomic session state, pass-cap enforcement (`passes_used <= max_passes`), idempotent `request_id` checks, and $0\text{ bytes}$ sent externally (`N03`) | Local SQLite (`sqlite3` built-in) vs. Plain JSON files vs. Hosted PostgreSQL | **Local SQLite (stdlib `sqlite3`)** (`~/Library/Application Support/<AppName>/focus.db`, `0600` permissions) — accepted v1 (`D05`, `D06`) | Supports `BEGIN IMMEDIATE` transactions and unique constraints for free and offline; no cross-device sync in v1 (`D05`). |
| **Additional tools (Classifier)** | Block timer extensions on off-topic redirects while staying $< 150\text{ MB}$ RAM and ₹0 cost (`F04`, `N02`, `N03`) | Static local domain/title rule list + 30s friction override vs. On-device LLM (Ollama/MLX) vs. Cloud LLM API | **Defer LLM; use local rule list + 30s override** | Near-zero RAM/CPU overhead and 100% offline privacy; higher risk of false alarms on vague tab titles (`D03`). |

---

## Weighted decision matrix (Desktop stack)

*Mandatory filter: Both candidates satisfy ₹0 cost, 100% offline execution (`N03`), and native macOS `NSWorkspace`/AppleScript access. Web apps and browser-only extensions were eliminated prior to scoring (`D01`).*

| Criterion | Weight | Python (`pyobjc` + `rumps`) | Swift + SwiftUI |
| :--- | :--- | :--- | :--- |
| **v1 Build Speed & Familiarity** | 40% | 5 (2.00) | 3 (1.20) |
| **macOS API & UI Polish** | 25% | 3 (0.75) | 5 (1.25) |
| **Resource Efficiency (`N02`)** | 20% | 4 (0.80) | 5 (1.00) |
| **Packaging & Portfolio Demo** | 15% | 4 (0.60) | 4 (0.60) |
| **Weighted Total** | **100%** | **4.15** | **4.05** |

**Sensitivity check:** If the most uncertain weight—*v1 Build Speed & Familiarity*—is lowered from 40% to 20% and *macOS API & UI Polish* is raised from 25% to 45% (prioritizing a long-term native Mac product over a 2–3 week MVP), **Swift + SwiftUI** rises to **4.45** and overtakes **Python (3.75)**. Because the current goal is a fast, ₹0 v1 MVP to validate the workflow, Python wins for v1. Both Python (`pyobjc-framework-Cocoa` + `rumps` + stdlib `sqlite3`) and Google Chrome are now locked as the accepted v1 choices (`D06`).

---

## Evidence

### Planned experiments (Status: Untested)

1. **Experiment 1 — Concurrent Emergency Pass clicks (Race Condition)**
   * **Question:** Can two rapid clicks on **Use 5-Min Pass** bypass the 2-pass cap (`F02`)?
   * **Setup:** One `ACTIVE` session with `passes_used = 1` and `max_passes = 2` in local SQLite.
   * **Trial:** Dispatch two concurrent `activate_pass` calls—first with the *same* `request_id`, then with two *different* `request_id`s.
   * **Expected result:** Same `request_id` returns the existing pass idempotently; different `request_id`s result in one accepted pass (`passes_used = 2`) and one `409 Conflict` under a `BEGIN IMMEDIATE` transaction.
   * **Status:** *Untested (planning stage).*

2. **Experiment 2 — Interception Latency & Resource Overhead (`N01`, `N02`)**
   * **Question:** Does polling Google Chrome via `osascript` every 0.5–1 second stay under $< 1\text{ s}$ latency, $< 2\%$ CPU, and $< 150\text{ MB}$ RAM with 15+ open tabs?
   * **Setup:** Prototype script running `NSWorkspace` observer + `osascript` tab check for 60 minutes during a normal coding session.
   * **Trial:** Record timestamps from tab/app switch to hide/redirect completion, and sample CPU/RAM via `ps` / Activity Monitor.
   * **Status:** *Untested (assumption based on standard macOS AppleScript behavior).*

### Reconsideration triggers

* **Switch from Python to Swift + SwiftUI:** Revisit if `osascript` subprocess spawning causes CPU usage to exceed $2\%$ (`N02`) or if packaging the Python runtime creates friction for early testers (`D01`).
* **Replace AppleScript with a browser extension or local proxy:** Revisit if a macOS/Chrome update breaks AppleScript tab access or if Safari/Firefox support becomes a v2 priority (`D02`, `D06`).
* **Adopt an on-device local LLM (Ollama/MLX):** Revisit if real-world testing shows users hitting the 30-second friction override more than twice a week due to static rule false alarms (`D03`).
* **Move beyond local SQLite:** Revisit only if v2 introduces multi-device sync or shared accountability sessions (`D05`).