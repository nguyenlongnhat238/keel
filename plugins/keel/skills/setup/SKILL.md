---
name: setup
description: Interactive project bootstrap. Scans the current root folder (one or many git repos), asks grouped questions with AskUserQuestion and generates a complete .claude/ setup (CLAUDE.md, rules, permissions, security hooks, subagents, git flow, worklog/memory/plan, daily commands). Re-run to continue, edit a part, upgrade or start over.
argument-hint: "[--preset <team.json>] [--from <answers.json> --yes]"
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" *), Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" *), Bash(py -3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" *), Bash(claude plugin install *), Bash(claude plugin list *), Bash(claude plugin marketplace add *), Read, Glob, Grep, AskUserQuestion
---

# /keel:setup

You run the whole setup **inside this chat**. A deterministic helper does scanning, question selection, state, rendering, merging and backups; you do the conversation and the parts that need judgement (drafts, analysis, conflict explanations).

Arguments: `$ARGUMENTS`

## Helper
```
CTL='python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" --root "${CLAUDE_PROJECT_DIR}"'
```
Run it with Bash as `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" --root "${CLAUDE_PROJECT_DIR}" <command>`. Every command prints JSON. `answer` and `apply` read plain text from stdin; pass it with a quoted heredoc (`<<'KEEL' … KEEL`) in the form shown below, one command per Bash call. Do not send JSON: Claude Code would ask the user before every such command. If `${CLAUDE_PLUGIN_ROOT}` is not expanded, use `${CLAUDE_SKILL_DIR}/../../scripts/setupctl.py`. On Windows, `python3` is often missing or only prints a Microsoft Store message: use `python` or `py -3` in its place, in every command. If none of them works, stop and tell the user Python 3.8+ is required. On Windows also check that Git Bash is there (the Bash tool works): keel's hooks need it.

## Hard rules
- **Never write project files yourself.** All output goes through `plan` → user confirmation → `apply` (backups are automatic). The only file you may edit is a staged merge file under the staging dir, to resolve conflict markers. One exception: the **starter code** of section 3, written only inside the new part folders listed in `scaffold-plan.starter[*].path`, only as new files, after the user confirmed the scaffold.
- Never modify user-level files (`~/.claude/*`, global git config, shell rc). Git identity is only set with `git -C <repo> config --local`, after confirmation.
- Never read `.env` values (key names only: `sed 's/=.*//' <file>`). Never ask for tokens or passwords in chat; credentials go into files the user fills in, or into CLI credential stores.
- Ask with **AskUserQuestion**, passing the `ask` objects from `questions` **unchanged** (they already respect 1–4 questions, 2–4 options, 12-char headers, Recommended first). Never invent extra options.
- **Language comes first.** Until Q1 is answered, write in English (short). After Q1 use the chosen language for everything you say and write.
- Keep the user oriented: one short line before each group ("Phase 4/11: Repository").

## 1. Start
1. `version`, then `scan` (keep the JSON in mind: repos, stacks, docker, env files, existing config).
2. Arguments:
   - `--from <file> --yes` (non-interactive): `load-preset <file> --mode from`, `autofill`, then go to the plan step and apply with default decisions (`</dev/null`); print the summary. No questions.
   - `--preset <file>`: `load-preset <file> --mode preset` (values become the recommended answers), then continue normally.
3. **Language first** (skip with `--from`): `questions --phase language`. If the batch holds Q1 (fresh run, or the language was reset), ask **only Q1**, before anything else and before showing the scan summary. Pass its `ask` unchanged: it is in English on purpose, so anyone can choose. Record it at once with `answer --phase language` (Q1 only). From here on, use that language for every message, including the backup and resume questions below. If the user typed another language under Other, talk in it; generated docs then use English. If Q1 was answered in an earlier run, use the saved language (`status`/answers `lang`). Q2/Q3 come later in the normal phase loop.
4. **Existing `.claude/` not made by keel** (`scan.pre_backup.suggested`): before anything else, ask (AskUserQuestion, header "Backup", in the user's language), mentioning the file count and any `existing_backups`. It stays offered until the first `apply`; when you continue an unfinished setup and `existing_backups` already holds its copy, do not ask again:
   - **Back up first** (Recommended): copies `.claude/` and root `CLAUDE.md`/`.mcp.json` into `.claude.bk-<timestamp>/`.
   - **No backup**: setup still never overwrites silently, and every file it modifies is backed up to `.claude/.backup/`.

   On yes, run `pre-backup --yes` and report the folder name. `settings.local.json` is not copied (secrets stay only in the original), and on a git root the copy is excluded via `.git/info/exclude`. The legacy phase will then offer to compare with this copy.
5. If `scan.setup_exists`: run `status`.
   - **`upgrade_available`** (the plugin was updated): go straight to the upgrade, without a menu and without asking anything again.
     1. Run `whats-new`. Say in one or two lines: version from → to, and how many new questions there are ("the rest of your answers stay as they are"). Mention that `/keel:setup-reset` or "start over" is the way to answer everything again.
     2. Run the phase loop. It returns **only** questions that are new, that gained choices since the user answered, or that belong to something new in the project (a new repo). Never re-ask, re-confirm or re-draft an answered part, and do not run `phase-reset`. If there is nothing new, go on without asking.
     3. Go to section 4. Files that the user did not edit are updated; ask only about the entries of `needs_decision`. In the review show what changed, not the whole setup again.
   - **Otherwise** ask (AskUserQuestion, header "Setup"):
     - **Continue** (Recommended when `next-phase` returns a phase, or one is deferred): only what is unanswered.
     - **Edit part**: ask which phases (multiSelect; split the 11 phases over up to 3 questions in one call: `language, legacy, context, repos` / `security, git, tickets, docker` / `architecture, agents, workflow`), then `phase-reset --phase <ids…>`; previous answers become the recommendations.
     - **Start over**: follow the `/keel:setup-reset` flow (dry run → confirm → `reset --yes`), then start fresh. This is the only path that asks everything again.
6. **Fresh run**: show the scan summary (repos with stack, docker, CI, env files by name, existing Claude config) before the first question of a fresh run.
7. **Quick or full**: when the project has code, the language phase asks `Q1q` next, alone. On **Full**, go on with section 2. On **Quick**:
   1. `quick` returns one batch of four questions from several phases. Ask all four in one AskUserQuestion call.
   2. Record them with `quick --answers <<'KEEL' … KEEL`, same sections as `answer` (`@@ skip <id>` for a dismissed one). All other questions get their default. Do not run the phase loop.
   3. Read `phases/context.md`, `phases/repos.md` and `phases/architecture.md` for how drafts are written, then go to section 4. Its `gaps` step matters most here: it lists the project summary, architecture, relations and conventions, which you write from the source without asking.
   4. In the review, list the defaults in one short table: permissions, commit style, autocommit, agents, hooks. Say that `/keel:setup` → **Edit part** opens any of them, and that specialist agents and extra skills are there but were not added.

## 2. Phase loop
Phases in order: `language, legacy, context, repos, security, git, tickets, docker, architecture, agents, workflow`.
The `legacy` phase compares any previous Claude/AI setup (e.g. `.claude.bk`, an unmanaged `.claude/`, `AGENTS.md`) and its history with the new one; when it was used, its comparison is the primary source for every later draft (see `phases/legacy.md`).
Trust order for every draft: the source's own documents (context phase, `docs`) → the previous setup (`legacy`) → inference from code. Report contradictions instead of silently choosing.
When an option's description starts with "Detected in the source" / "Phát hiện từ source", the helper read it from the repos: mention that evidence in your one-line intro.
Pick the next one with `next-phase` (`--include-deferred` when continuing; for a deferred phase run `phase-reset --phase <id> --only-deferred` first). For each phase:
1. `questions --phase <id>`. If `batch` and `pending_texts` are both empty, there is nothing to do here: go to the next phase silently.
2. Otherwise, if `${CLAUDE_SKILL_DIR}/phases/<phase>.md` exists, Read it once: it says what to prepare (drafts, analyses, printed lists) **before** asking. Prepare only what the returned questions need. If `batch` is not empty: prepare what the phase guide asks for, then call AskUserQuestion with the list of `batch[*].ask`. If a batch entry has `explain` (e.g. the history storage choice), print it in full (it is markdown) right before the question, so the user can compare the options.
3. Map the result back: for each batch entry, take the chosen label(s) or the user's free text, and any note the user added. Send
   ```
   … answer --phase <id> <<'KEEL'
   @@ answer <id>
   <label or free text>
   @@ choices <multi-id>
   <label>
   <label>
   @@ note <id>
   <user note>
   @@ text <text key>
   <markdown text, any number of lines>
   @@ skip <id>
   KEEL
   ```
   Answering a question again replaces the whole answer, including the text under Other and the note. When a batch entry has `saved_other` or `saved_note`, show them in full before asking (the question itself shows only the start), and send them again if the user wants to keep them. If the response lists `dropped`, tell the user in one line what was removed.
   Start every line at column 0. Use `answer` for one choice or free text, and `choices` (one label per line) for `multiSelect` questions. Leave out the sections you do not need. If the user dismissed or skipped a question, send `@@ skip <id>` (the default is used and reported at the end). If they want to skip the rest of a phase: `autofill --phase <id>`.
4. The response contains the next `batch` and `pending_texts`. For each pending text:
   - the user chose a **draft** → send the draft you showed (apply their notes);
   - the user chose **interview / enter in chat** → ask in one plain chat message for exactly what is needed, wait for the reply, then send it as `@@ text <text key>`.
   Loop until `done: true`, then move to the next phase.

## 3. Scaffold (only when the repos phase answered Q10 = scaffold)
Q10 is offered when no repo has source code yet (no repo, or only README/docs). The repos phase then plans every part: language (backend), framework, folder name (an existing empty repo is offered first), package manager, runtime and framework versions, structure, tests, lint, ORM, database, API style, auth, extra libraries, then Docker. Questions with a single possible answer are skipped.

1. `scaffold-plan`. Print the plan per part as a table (cwd → command → why), then `problems` and any `requires_missing` tools (tell the user how to install them; do not install system tools yourself). Ask: run all (Recommended) / step by step / skip. The commands download packages: say so.
2. Run the approved `steps` with Bash, in order, each in its `cwd`. On a failure, show the error, suggest a fix, and ask before retrying or skipping. Never use sudo.
3. **Starter code**: for each `starter` entry, launch a general-purpose subagent with `model: sonnet` (the project agents do not exist yet at this point), in parallel across parts, with the whole entry as its brief. It must:
   - write only inside `path`, create new files only, and follow `structure`/`dirs` and the chosen libraries;
   - add the entry point, config from environment variables (`.env.example` with key names only; never create `.env`), one health/home route or page, one example module in the chosen structure, one passing test, the linter config, and a short README section with the `commands`;
   - if `docker` is `compose`/`dockerfile`: a Dockerfile per part, and for `compose` one root `docker-compose.yml` with the parts plus the chosen database (credentials only as `${VAR}` placeholders);
   - run `commands.test` and `commands.lint` and fix until both pass (or report why not).
   Then show the tree of created files and the test/lint results.
4. `finish` (first commit per repo): show the commands and run them only after the user confirms. They use the user's git identity; offer to skip.
5. `scan` again and continue the repos phase: the new repos now get role, command and convention questions. For Q9, recommend "analyse": conventions are derived from the code just written plus the spec (see `phases/repos.md`). The spec itself is written to `<docs>/scaffold-spec.md` with the other files at apply time.

## 4. Complete from the source, review & write
0. **Fill the gaps yourself.** Run `gaps`. It lists sections that are still empty although the source may hold the answer, links found in the source's documents, and facts not documented yet. Without asking new questions:
   - look up what is missing (documents first, then code; `explorer`-style searches in parallel for several repos) and send it with `answer --phase <phase>` as `@@ text <text_key>`;
   - write only what the source supports, naming the file it came from when that helps. Leave the rest empty; never invent, and never overrule a "no"/"none" answer;
   - run `gaps` once more, then mention in the review what was completed automatically.
   Tool versions, key libraries, extra commands, env samples, migrations, API specs, CI and compose services are rendered into `CONTEXT.md` by the helper itself.
   If the user has documents inside `.claude/`, make sure `tidy.docs` was sent (see `phases/context.md`).
1. `plan` (staging goes to a temp dir; the JSON has `tree`, `changes`, `needs_decision`, `post_actions`, `defaults_used`).
2. Show the user:
   - the tree of files to create/update/merge (skip `unchanged`/`skip`),
   - a compact table of the key decisions (language, previous setup inherited (what was carried, `legacy_carried` / `legacy_collisions`), repos and roles, AI presence, git flow, autocommit, tickets/MCP, docker, agents and models, plugins, hooks),
   - **defaults used** for skipped questions,
   - **instructions that will stop working** (`env_guard_conflicts`): existing documents or skills that tell Claude to load or read an env file (e.g. `. .env`), which the env guard blocks after setup. List them as `file:line` and suggest moving that step into a script of the project that loads the file itself (the guard judges the command, not what a script does). Change the documents only after a yes;
   - **clean-up** (`tidy`): how many memory/plan/worklog/backlog files go into the database (`history`), which documents were integrated where (`docs`, `replaced`), which lines will then point to a file that is gone (`stale_references`: say so before the user approves), and what stays (`kept`, `not_integrated`, `problems`). A backlog file that lists several items (`BACKLOG.md`) becomes one entry per heading; `backlog/README.md` stays where it is, Fix every `problems` entry. For each `not_carried_over` list (links and code of the old document found in no new file), add what is still valid and run `plan` again; name what you left out on purpose,
   - **files that go away** (`retired`): copied skills the user no longer chose, and keel scripts this setup does not use any more. `remove` lists the files `apply` deletes (after a backup), `kept` what stays and why,
   - **keel's folder** (`moves`, only for a project set up with keel 0.12 or older): say in one or two lines that hooks, templates, the history tool and the saved answers move from their own folders in `.claude/` into `.claude/keel/`. Files the user put in the old folders stay there. `settings.json` and `.mcp.json` get the new paths by themselves. List `references` as `file:line` (`now` = the new path): these are the user's own lines; offer to fix them after `apply`, and edit only after a yes. `git_hooks.refresh` are keel's own pre-commit hooks, updated by `apply`; for each of `git_hooks.changed` (the user edited it) say that it no longer finds the secret scanner until `.claude/keel/hooks/git-pre-commit.sh` is copied over it, and offer that. The hooks leave small scripts under their old names, so that a session that is open right now is not blocked until it has read the new settings; keel removes them after a day,
   - **what the user took out** (`left_out`): entries keel wrote earlier into `settings.json` or `.mcp.json` that the user removed, moved to another list or changed. They stay as the user left them. List them in one line each; for a `permissions.deny` rule or a hook such as `env_guard.py` or `secret_scan.py`, say what is no longer protected. To get one back, the user adds it to the file again,
   - for every `merge`/`conflict*` change: a short summary of its diff (Read the `diff` file; do not dump long diffs).
3. For each entry of `needs_decision`, ask (≤4 per AskUserQuestion call) with its `options`:
   `keep` = keep my version · `new` = use the new version · `merge` = 3-way merge (if `merge_clean` is false, Read the staged file `<staging>/merged/<dest>`, show the conflicts, resolve them with the user and Edit that staged file so no `<<<<<<<` markers remain) · `default_decision: merge` on a file with old paths means the merge is clean and is the recommended choice. `rename` = install ours as `pk-<name>` · `skip` · `replace` (a backup is made).
4. Final confirmation (AskUserQuestion): **Write files** (Recommended) / **Edit a phase** (back to step 2 with `phase-reset`) / **Cancel** (nothing written; answers are kept for next time).
5. `apply --staging <dir>` with one `<decision> <dest>` per line on stdin (`<<'KEEL' … KEEL`), only for the files the user decided on. With no decisions, use `</dev/null`: the defaults apply. If it reports stale files, run `plan` again.

## 5. After writing
0. **Tidy** (post action `tidy`): the user already approved it in the review, so run `tidy --auto` right after a successful `apply`, without another question. History is imported into `.claude/data/history.db` and read back; then the imported files and integrated documents are removed, each copied to `.claude/.backup/<timestamp>/` first.
   - `--auto` removes only files that also exist in a pre-setup backup (`.claude.bk-*`) and are not tracked by git. If it returns `needs_confirmation`, say why (`kept[].reason`), ask once, and on yes run `tidy --yes`.
   - `stale_references` lists lines in `CLAUDE.md` and `.claude/` that still point to a removed file or folder (`now` = where the content went). List them as `file:line`. keel does not edit them: offer to fix them, and edit only after a yes.
   - Report the numbers: entries imported, files removed or moved, what was kept and why, `redacted_files` (secrets masked in the database), and the undo command `/keel:setup-reset --restore <timestamp>`.
1. `post_actions`: list them. Run the ones with `commands` only after the user confirms (one AskUserQuestion, multiSelect, ≤4 per question). Things only the user can do, print as instructions:
   - `plugins` (has `commands`): only what cannot be a skill (LSP servers, hooks, commands); skills are already in `.claude/skills/`. Include them in the confirmation question as "Install the chosen plugins now (project scope)". On yes, run each `claude plugin install <id>@<marketplace> --scope project` with Bash, then `claude plugin list --json` to verify. Report failures honestly, e.g. a marketplace that is not added: suggest `claude plugin marketplace add anthropics/claude-plugins-official`. LSP plugins also need the language server binary on PATH; say which one. Restart is needed to load them;
   - `skill_import` (has `commands`): copies the skills of plugins the user typed into `.claude/skills/`. Include it in the confirmation question;
   - `mcp`: ticket servers need `/mcp` to sign in. `keel-memory` needs nothing: it is approved for this project in `.claude/settings.json` and starts once the folder is trusted;
   - `team_db` (only when sharing through PostgreSQL was chosen): the user writes `KEEL_TEAM_DB` into `env` of `.claude/settings.local.json` in their own editor; show the example that `init` prints, never ask for the password and never write it yourself. Ask **separately** before `init --install` (it downloads `psycopg` from PyPI into `.claude/.cache/keel/`). Then run `push-existing` without `--yes`, show the list, and run it with `--yes` only on a clear yes: everybody with access to the database can read those entries. Without a database at hand this can wait; the history works without it;
   - `codemap` (only when the code map was chosen): `installed: true` → `commands` just build the map; include it in the confirmation question. `installed: false` → graphify goes into the user's account, so ask **separately**, naming the package, its size and that it comes from PyPI; run `commands` only on a yes. With `user_steps` instead of `commands`, print those steps for the user; never pipe a downloaded script into a shell, never use sudo. Never run `graphify install`: it edits `CLAUDE.md` and adds its own hooks, which keel replaces;
   - `git_branch`: show its `info` with the command. "exists on the remote as …" → the command only creates the local tracking branch. Remote branches are as of the last fetch: suggest `git fetch` before confirming, and run `plan` again if that changes the answer. Without `commands` it is only information (one of several repos lacks the branch, maybe on purpose): mention it, do not offer to create the branch. If the user says that repo works differently, send `@@ text repos.<id>.strategy` (`trunk`, `github_flow`, `master_testing`, `gitflow`, a single branch name, or `main + staging (merge: squash)`; empty = same as the project) in the git phase and run `plan` again;
   - `trust`: only there when this folder is not trusted yet. Put it **first** in the final summary and say plainly that memory and the other pre-approved commands keep asking until the user does it. Never edit `~/.claude.json` for them;
   - `docs_cleanup` (has `commands`): ask separately and plainly, e.g. "Move docs/ (N files) into .claude/docs/source?" or "Delete docs/ (N files)? A copy goes to .claude/.backup/". Run it only after `apply` succeeded and on an explicit yes. First run the same command without `--yes` to show the dry run;
   - `cli_auth`: `! gh auth login` / `! glab auth login`;
   - `sudo`: explain the chosen mode (`user_runs`: run `! sudo …` yourself; `sudoers`: show a `visudo` snippet limited to the exact commands the user names, never `ALL`; `askpass`: they set `SUDO_ASKPASS` in `.claude/settings.local.json` to a GUI helper such as `ssh-askpass`/`zenity`; never store a password).
2. `validate`; report problems and warnings honestly.
3. Final summary: files written (count + backup path), decisions, defaults used, deferred phases (re-run `/keel:setup` → Continue), and next steps: restart Claude Code (or open a new session) so the new settings, hooks, agents and skills load; review `.claude/settings.json` permissions; `/view-history` opens the history in the browser (when a history database or index was set up); `/tasks` shows the running agents with their model and effort (when agents were set up); `/keel:update` checks keel and its tools for new versions; fill `.claude/settings.local.json` if it was created.
