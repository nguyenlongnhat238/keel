<p align="center"><img src="plugins/keel/.claude-plugin/icon.png" width="128" alt="keel"></p>

<h1 align="center">keel</h1>
<p align="center"><b>Lay the keel of every project.</b><br>An interactive Claude Code plugin that sets up a complete, safe <code>.claude/</code> folder for single- or multi-repo projects, right inside your chat session.</p>

---

## What it does

Open Claude Code at the root folder of a project (one repo, many repos side by side, or an empty folder) and run:

| Command | What it does |
|---|---|
| `/keel:setup` | Scans the folder (repos, stacks, Docker, CI, remotes, env files), asks grouped questions with `AskUserQuestion`, previews every file and diff, then writes the setup. Re-run it to **continue**, **edit a part**, **upgrade** or **start over**. |
| `/keel:setup-status` | Shows which phases are done/pending/deferred, which generated files are intact/modified/missing and which answers produced them, plus validation results. |
| `/keel:setup-reset` | Removes what setup generated, after a timestamped backup. Keeps memories, plans, worklog and `settings.local.json` unless asked. Supports `--dry-run`, `--include-workdata` and `--restore <ts>`. |

Generated (depending on your answers):

```
<root>/
├── CLAUDE.md                  short entry point (<150 lines) with @imports
├── .mcp.json                  official remote MCP servers (Jira/Atlassian, GitLab, GitHub, Linear), OAuth, no tokens
├── .claude/
│   ├── settings.json          permissions allow/ask/deny, hooks, attribution, enabledPlugins
│   ├── CONTEXT.md  GIT.md  WORKLOG.md  DOCKER.md  ARCHITECTURE.md
│   ├── rules/                 security, language, no-ai-attribution, workflow, <repo>-conventions (path-scoped)
│   ├── agents/                explorer (haiku), planner (opus), coder (sonnet), reviewer, doc-writer
│   ├── skills/                /start-task (plan mode), /finish-task, /sync-context
│   ├── memdb/                 keel-memory: SQLite FTS5 index + MCP server over memories/plans/WORKLOG
│   ├── hooks/                 .env guard, secret scan (gitleaks or built-in), SessionStart, ticket detection, Stop reminder
│   ├── templates/ memories/ plans/ decisions/
│   └── setup/                 answers.json, state.json (resume, upgrade, status)
└── <repo>/CLAUDE.md           per-repo commands and convention link
```

## Principles

- **Learns from what exists.** Git questions recommend the branching, naming and commit style the repos already use, with evidence. A previous setup is compared with the new one, and its useful agents, skills, rules, memories, worklog and permissions are carried over. A previous setup can be an old `.claude.bk`, an unmanaged `.claude/`, `AGENTS.md`, `.cursorrules` and so on, plus its git history. Stale parts are dropped, and the key notes and history land in `CONTEXT.md`.
- **Searchable work history.** Memories, plans, decisions and WORKLOG stay plain files, so they can be reviewed and diffed. A local SQLite FTS5 index makes them searchable by keyword, ticket and date range; accents are optional, so `thoi gian` finds `thời gian`. Claude queries it through the bundled `keel-memory` MCP server (stdio, stdlib only, no network). The index refreshes itself on every query, lives in `.claude/.cache/` (gitignored, rebuildable) and has secrets redacted. CLI: `python3 .claude/memdb/keel_memdb.py search <words> [--ticket X] [--since YYYY-MM-DD]`.
- **Ticket-aware without commands.** When a prompt mentions a ticket id or link (Jira, GitLab, GitHub, Linear), a `UserPromptSubmit` hook injects related history from `keel-memory`, plus a pointer to the start-task flow. This happens once per ticket per session. Ticket prefixes are learned from git history, so `UTF-8` is never taken for a ticket. `/start-task` explores read-only, plans in real **plan mode** (approval via `ExitPlanMode`) and creates the branch only after approval.
- **Installs what you pick.** Chosen plugins and skills (superpowers, LSPs…) are installed at project scope after one confirmation.
- **Never overwrites silently.** Existing `settings.json` and `.mcp.json` are merged additively. An existing `CLAUDE.md` gets a managed block. Name clashes offer rename (`pk-<name>`), skip or replace. Every change is backed up to `.claude/.backup/<timestamp>/`.
- **Respects your edits.** Files are tracked by hash. If you edited a generated file and the template changed, you choose *keep mine*, *use new* or a *3-way merge*.
- **Never touches user-level config.** Only files inside the project folder are written. Git identity is set with `--local` only.
- **Security enforced by hooks, not just words.** `.env` values can't be read (key names only, via `.claude/hooks/env-keys.sh`). Commits and pushes are scanned for secrets. `sudo`, push and MR/PR always ask.
- **Optional "no AI footprint" mode.** It turns off attribution, adds a rule against mentioning AI anywhere in the repo, and hides `.claude/` via `.git/info/exclude` instead of `.gitignore`.
- **Cost-aware subagents.** haiku explores, opus plans once, sonnet codes, and the main session decides.
- **Bilingual.** Questions and generated docs are available in English and Vietnamese, and docs inside the repo can use a different language from the chat.

## Install

Requirements: Claude Code, Python 3.8+ on `PATH` (stdlib only) and git. `gitleaks` is optional.

In Claude Code:
```
/plugin marketplace add nguyenlongnhat238/keel
/plugin install keel@keel
```
Or from a shell:
```bash
claude plugin marketplace add nguyenlongnhat238/keel
claude plugin install keel@keel
```

To update: `/plugin marketplace update keel`, then run `/keel:setup` → **Upgrade** in each project.

Non-interactive or team presets:
```
/keel:setup --preset team.json                 # team answers become the recommendations
/keel:setup --from answers.json --yes          # no questions (CI / reproducible)
```
Export a preset from a configured project with `python3 <plugin>/scripts/setupctl.py export-preset team.json`.

## How it works

The skills drive the conversation. A deterministic, dependency-free helper (`plugins/keel/scripts/setupctl.py`) does everything that must be exact and testable:

- scanning the project
- choosing questions (a bilingual bank with conditions and defaults)
- keeping state per phase
- rendering templates
- JSON and block merges
- 3-way merges
- backups, reset and restore
- validation

Every command prints JSON.

```
plugins/keel/
├── skills/            setup, setup-status, setup-reset (+ per-phase drafting guides)
├── scripts/           setupctl.py + keel/ package
├── questions/         bank.json
├── templates/         core/{en,vi}, agents, daily-skills, hooks, stacks/*.json, manifest.json
└── tests/             unittest suites (setup lifecycle + hooks)
```

Supported stack detection and scaffolding covers Node, NestJS, Next.js, React/Vue (Vite), Go, Python, FastAPI, Django, Spring Boot, Laravel, .NET and Flutter. Stacks are plain JSON files in `templates/stacks/`, so adding one is easy.

## Development

```bash
claude --plugin-dir plugins/keel                       # load for one session
python3 -m unittest discover -s plugins/keel/tests -v
claude plugin validate plugins/keel
```

## License

[MIT](LICENSE)
