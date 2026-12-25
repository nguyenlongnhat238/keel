# Phase guide: legacy (previous setup)

Goal: never lose what the team already taught Claude (or another assistant). Compare the old setup with what keel will generate, keep the best context and history, drop what is stale.

## Before asking L1
1. Run `legacy`. It lists the sources:
   - `backup_dir`: an old `.claude` copy such as `.claude.bk`. Its files can be carried over.
   - `current_dir`: an unmanaged `.claude/`, which stays in place.
   - `repo_dir`: `<repo>/.claude` or `<repo>/CLAUDE.md`.
   - `ai_file`: `AGENTS.md`, `.cursorrules`, `.cursor/rules/`, copilot instructions and similar files.

   The output also has `history` (git log of those files).
2. If nothing is found, just ask L1 (default "No, start fresh"). Do not read anything.
3. If something is found, read it with Read, but only:
   - Each source's `CLAUDE.md`, `docs` (e.g. CONTEXT.md, ARCHITECTURE.md, GIT.md), `rules/*`, `agents/*`, `commands/*`, `skills/*/SKILL.md`.
   - The 10 newest `memories/` and `plans/` files, and the last ~80 lines of `WORKLOG.md`.
   - The `ai_file`s.

   **Never** read `settings.local.json`, `.env*`, or any file the env guard blocks. Settings are already summarised for you (rule lists, hook event names, env key *names*).
4. Print a compact comparison (≤25 lines) in the chat language:
   - **Keep** (good and still true): project facts, commands, conventions, gotchas ("always run X after Y"), decisions, useful custom agents/skills/commands. Each item gets its source (`.claude.bk/CLAUDE.md`).
   - **Outdated / conflicting**: commands that no longer exist in `package.json` and similar files, paths that are gone, rules that contradict the scan or keel's security rules (e.g. an old `allow` of `git push` or `.env` reads: keel keeps those as ask/deny).
   - **Missing in the old setup**: what keel adds (security hooks, git flow, worklog…).
   - **History**: 3–6 highlights from git history, WORKLOG and memories (what changed, why, recurring problems).
   - **Name clashes**: `will_carry` is not ready until L1 is answered. After L2 is answered, run `legacy` again: `collisions` lists old files with the same name as keel's (e.g. `agents/explorer.md`). Say what is unique in the old one; it goes into the notes or into a later phase, never by overwriting keel's file.
5. Then ask the batch.

## After the answers
- **L1 = other path**: if the user typed a path in Other, it is already stored. Otherwise ask for it in one message and send it as `texts["legacy.paths"]` (comma-separated, relative to the root or absolute). Then run `legacy` again and do step 3–4 for the new source.
- **Documents inside `.claude/`**: see "Integrating the user's own .claude documents" in `context.md`. Rules (`rules/*.md`) can be integrated the same way, into `common-conventions.md` or a repo's conventions file. A rule that fits nowhere stays where it is.
- **L2 (carry over)**: files are copied as-is into `.claude/`, only where keel has no file of the same name, and they are never overwritten on later runs. WORKLOG replaces the empty template. Permissions are merged, with keel's ask/deny still winning.
- **L3 = save** → send `texts["legacy.notes"]`. It goes into CONTEXT.md under "Notes & history". Keep it ≤30 lines with the two lists below, and skip anything that a later phase will place better: project summary, glossary, conventions and docker commands go there.
  - Key notes and gotchas, each with its source.
  - History highlights, as `- YYYY-MM-DD: what/why`.

## Later phases
When `legacy.mode` is not `none`, the comparison is your **primary source** for drafts:
- context summary, links and glossary (context phase);
- conventions (repos);
- docker commands;
- architecture;
- agent models (agents).

Mark inherited lines briefly ("(from .claude.bk)") in the printed draft, not in the saved text.
