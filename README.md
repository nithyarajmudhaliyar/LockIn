# LockIn (macOS)

Software developers and coding students on macOS currently use blocklist extensions, built-in OS focus modes, or willpower to stay on task during deep-work sessions. When unconscious habit loops kick in—opening YouTube, running random searches, or switching to already-open distracting tabs and installed web apps (PWAs)—flow state breaks, while rigid blockers either trap users out of urgent interruptions (like an important email) or get uninstalled out of frustration.

LockIn is a ₹0, 100% local macOS desktop app that flips the model to a strict **allowlist** across both desktop apps/PWAs and browser tabs in one place, paired with a capped **5-minute Emergency Pass** and non-chaining redirect timers. We will verify this by measuring interception latency ($< 1\text{ s}$), resource overhead ($< 2\%$ CPU and $< 150\text{ MB}$ RAM), and real-world coding sessions. One key assumption still to verify is whether static local domain/title rules cause too many false alarms on vague tab titles before requiring a local LLM in v2.

## Start here

Explore the project plan in order:

1. Read the [requirements](docs/REQUIREMENTS.md) (`F01`–`F04`, `N01`–`N04`) and the [roadmap](docs/ROADMAP.md) (v1 MoSCoW scope and one-minute demo script).
2. Review the [technology choices](docs/TECH_STACK.md), [architecture and data model](docs/ARCHITECTURE.md), and [engineering practices](docs/BEST_PRACTICES.md).
3. Check the [AI context](AI_CONTEXT.md) and [agent instructions](AGENTS.md) before using AI tools in this repository, and track changes in the [decision log](docs/DECISIONS.md) and [progress log](docs/PROGRESS.md).
4. Once all ten Markdown files are reviewed for private information, initialise the local Git repository and verify the first commit:

```sh
git init
git add README.md AI_CONTEXT.md AGENTS.md docs/*.md
git status
git diff --cached
git commit -m "Document project scope and AI instructions"
git log -1 --oneline
git ls-tree -r --name-only HEAD
```

## Project status

**Stage:** Planning (Step 21).

Only the planning and architecture documents are ready. No application code, macOS enforcer scripts, or automated tests exist yet. Tested installation, permission setup, and run commands will be added here once v1 implementation begins.
