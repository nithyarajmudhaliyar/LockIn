# Instructions for coding assistants (LockIn)

Read `README.md`, `AI_CONTEXT.md`, `docs/PROGRESS.md`, and the relevant design documents (`docs/REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, `docs/TECH_STACK.md`, `docs/DECISIONS.md`) before making changes. Inspect existing files. If instructions conflict—for example, a request asks for a deferred feature like Firefox support, a local LLM, or cloud sync—explain the conflict against `docs/ROADMAP.md` and ask for clarification before editing.

- **Plan substantial changes before editing.** Stay strictly within the requested scope (v1 macOS allowlist app for **LockIn**).
- **Preserve existing conventions and unrelated work.** Ask before changing the approved Python (`pyobjc` + `rumps`) + AppleScript + local SQLite stack or adding new dependencies.
- **Protect user data and safety:** Never include secrets, local SQLite databases (`*.db`), logs (`*.log`), or personal browsing data in examples or commits. Never force-push or perform destructive Git operations. Never write code that force-kills user apps or tabs on timer expiry (`D04`, `N04`).
- **Keep LockIn ₹0 and offline-first:** Do not introduce paid APIs, cloud backends, or outbound network telemetry (`N03`).
- **Run relevant checks.** Report changed files, check results, and anything left untested. Do not invent build or test commands that do not exist yet.
- **Keep documentation in sync.** Propose updates to `docs/DECISIONS.md` and `docs/PROGRESS.md` whenever work changes an agreed design or milestone.

## Project-specific checks

**Verified test command (Python 3.12 `.venv`):**
```sh
.venv/bin/pytest
```
*(Or activate `.venv` and run `pytest`. Verified on M1.1: `collected 0 items`, `no tests ran in 0.00s`, exit code `5`.)*

**Documentation and Git hygiene checks:**
- Verify all Markdown links across `README.md`, `AI_CONTEXT.md`, `AGENTS.md`, and `docs/*.md`.
- Confirm project name consistency (**LockIn**) and no leftover template placeholders.
- Before committing, run:
  ```sh
  git status
  git diff --cached
  git ls-tree -r --name-only HEAD
  ```
