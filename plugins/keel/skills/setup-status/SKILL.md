---
name: setup-status
description: Show the state of the project's /keel:setup - which phases are done, pending or deferred, which generated files are intact, modified or missing and which answers produced them, available upgrades and validation problems.
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" *), Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" *), Bash(py -3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" *), Read
---

# /keel:setup-status

Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" --root "${CLAUDE_PROJECT_DIR}" status` (fallback path: `${CLAUDE_SKILL_DIR}/../../scripts/setupctl.py`). Read-only: do not change anything. On Windows, use `python` or `py -3` when `python3` is missing.
Answer in the language stored in `.claude/keel/setup/answers.json` (`lang`; up to keel 0.12: `.claude/setup/`), otherwise the user's language.

If `initialized` is false: say that no setup exists here and suggest `/keel:setup`.

Otherwise present, compactly:
1. **Version**: plugin version vs the template version used; if `upgrade_available`, run `whats-new` as well and say how many new questions `/keel:setup` would ask (it keeps all earlier answers). This compares only what is on this computer; for newer versions of keel, graphify or imported skills name `/keel:update`.
   If `folder_trusted` is false, warn first: Claude Code ignores this project's allow rules, so `keel-memory` and other pre-approved commands still ask. The user fixes it by running `claude` in a terminal in this folder once and choosing "Yes, I trust this folder" (trusting a parent folder does not count).
2. **Phases**: a table `phase | status` (done / partial / pending / deferred). Deferred and pending phases → `/keel:setup` → Continue.
3. **Files**: a table `file | status | phase | from answers (keys)`; group `ok` files in one line when there are many. Explain statuses: `modified` = edited by the user (setup will offer keep/new/merge next time), `missing` = deleted (setup will recreate it), `kept-user-version` = the user chose to keep their version, `workdata` = created once and never touched again.
4. **Validation**: problems first, then warnings, each with a one-line fix suggestion.
5. **Backups**: the last ones with timestamps (restore with `/keel:setup-reset --restore <ts>`).
End with at most three suggested next steps.
