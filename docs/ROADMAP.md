# Roadmap

## Foundation
- [x] Agree on users, requirements, and release boundaries (`docs/REQUIREMENTS.md`).
- [ ] Review data design and technology trade-offs (`docs/ARCHITECTURE.md` drafted; `docs/TECH_STACK.md` pending).
- [ ] Commit all ten Markdown files and verify the commit (`docs/TECH_STACK.md`, `docs/PROGRESS.md`, `README.md`, `AI_CONTEXT.md`, and `AGENTS.md` remaining).

---

## First release

### Smallest complete journey
A macOS developer or coding student starts a 60-minute focus session by selecting allowed apps/PWAs (e.g., VS Code, ChatGPT) and open browser tabs (e.g., LeetCode) in one unified picker (`F01`). During the session, switching to an unallowed app or tab is intercepted in $< 1\text{ second}$ (`N01`). When an urgent email arrives, the user activates a capped 5-minute Emergency Pass for Gmail (`F02`), any external link clicked inside Gmail is constrained by a non-chaining 5-minute redirect timer (`F03`), and a local-first rule check blocks extending off-topic pages while offering a 30-second friction override for false alarms (`F04`). When the pass expires, Gmail is hidden—never force-killed (`N04`)—and focus returns to VS Code with $0\text{ bytes}$ sent off-device (`N03`).

### Requirement IDs covered
* **Functional:** `F01` (Unified allowlist & timer), `F02` (Capped 5-minute Emergency Pass), `F03` (Redirect timer on links), `F04` (Local rule check + 30-second friction override).
* **Quality & Access:** `N01` ($< 1\text{ s}$ interception latency), `N02` ($< 2\%$ CPU / $< 150\text{ MB}$ RAM), `N03` ($0\text{ bytes}$ sent externally), `N04` ($0$ unsaved tabs/apps force-killed).

### MoSCoW priority breakdown (v1)

| Priority | Feature | Why / what breaks without it |
| :--- | :--- | :--- |
| **Must have** | Unified macOS app/PWA (`NSWorkspace`) + single-browser tab (AppleScript) allowlist (`F01`) | Without both layers in one app, distractions leak through either desktop apps or already-open browser tabs. |
| **Must have** | Capped 5-minute Emergency Pass with safe hide/switch on expiry (`F02`, `N04`) | Without a safe escape hatch, urgent emails force users to quit the session or uninstall the app; force-killing risks losing unsaved drafts. |
| **Must have** | Non-chaining redirect timer on links opened during a pass (`F03`) | Without this, clicking one link inside Gmail opens an unrestricted browsing rabbit hole. |
| **Must have** | Local domain/title rule check + 30-second friction override (`F04`) | Without local rules, users can extend distractions endlessly; without the friction override, a false alarm traps them out of urgent work. |
| **Should have** | Guided macOS Accessibility & Automation permission setup screen | Workable fallback: manual README instructions, though first-time setup is clunkier. |
| **Could have** | Menu bar live countdown badge (showing remaining session or pass time) | Useful glanceable feedback if time remains; popover view is sufficient for v1. |
| **Won't have (v1)** | Local LLM classifier, Firefox/Zen support, saved profiles/analytics, Proof-of-Work unlocking, Windows/mobile sync | Explicitly deferred to keep v1 strictly ₹0, lightweight, and shippable within 2–3 weeks. |

### One-minute demonstration script (proves v1 works)
1. **0:00–0:15 (Setup & Lock — `F01`):** Open the menu bar popover, tick **VS Code** and the **LeetCode** tab in Chrome/Safari, set a timer, and click **Start Focus**.
2. **0:15–0:25 (Autopilot Block — `F01`, `N01`):** Try `Cmd+Tab` to Slack/Notes and open `youtube.com` in a new tab. Both are hidden or redirected back to the allowed workspace in $< 1\text{ second}$.
3. **0:25–0:45 (Emergency Pass & Redirect Trap — `F02`, `F03`, `F04`):** Click **Use 5-Min Pass** for Gmail (`1/2 passes used`). Open an email and click an off-topic link; show the new tab receiving a countdown with **Extend Timer** blocked by the local rule check.
4. **0:45–1:00 (Safe Snap-Back — `F02`, `N04`):** Let the pass timer expire. Gmail hides without closing any open draft, VS Code returns to the front, and attempting a 3rd pass after hitting the cap shows the disabled `0 passes left` state.

---

## Later versions

| Feature | User benefit | Evidence needed to prioritise it |
| :--- | :--- | :--- |
| **Proof-of-Work unlocking** (e.g., `git commit` or word-count trigger) | Prevents gaming timers by zoning out until the clock runs down; ties focus to real output. | Users report finishing timers without completing planned tasks during 2+ weeks of v1 usage. |
| **On-device local LLM classifier** (Apple MLX / Ollama) | Accurately distinguishes vague or nuanced work links from distractions while staying 100% offline. | Static domain/title rules trigger frequent false alarms (more than 2 friction overrides per week). |
| **Workspace Freeze & Parking Lot hotkey** (`Cmd+Shift+P`) | Hides chaotic tabs cleanly and captures intrusive thoughts/searches to review after the session. | Users report abandoning sessions or using Emergency Passes just to jot down random ideas or quick lookups. |
| **Multi-browser support (Firefox / Zen)** | Removes the Chrome/Safari lock-in for developers who prefer Gecko-based browsers. | Consistent requests from early testers/batchmates who cannot run v1 because Firefox is their primary browser. |
| **Saved focus presets & local session stats** | Starts recurring workflows ("Deep Coding", "Interview Prep") in one click instead of re-ticking apps each time. | Users run 5+ sessions per week with the exact same allowlist combination. |
| **Cross-platform / mobile companion** (Windows, iOS/Android) | Prevents users from bypassing laptop focus by picking up their phone. | Confirmed v1 retention on macOS and user feedback showing phone switching is the primary remaining distraction. |