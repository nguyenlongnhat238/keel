[← keel](../README.md)

# Setup in detail

What `/keel:setup` reads, asks and writes, and what it does with files you already have. It needs Python 3.8 or later (standard library only) and git. `gitleaks` is optional, and so is `graphify` (only for the code map).

## Recommended model: Opus 5.6, effort high

Setup reads your source docs, compares a previous setup and drafts `CONTEXT.md`, `ARCHITECTURE.md` and conventions from the code. That is analysis work, so run it with **Opus 5.6 at high effort**:

```bash
claude --model opus --effort high        # then: /keel:setup
```

`opus` stands for the newest Opus your account offers; `/model` shows which one that is, and `--model claude-opus-5-6` asks for exactly this one. The subagents keel creates use the same short names (`haiku`, `sonnet`, `opus`), so they move to newer models without a change in your project.

Or switch inside an open session with `/model opus` and `/effort high` before running `/keel:setup`. Once setup is done, switch back to your everyday model; the generated subagents already route work to haiku/sonnet/opus.

Non-interactive or team presets:
```
/keel:setup --preset team.json                 # team answers become the recommendations
/keel:setup --from answers.json --yes          # no questions (CI / reproducible)
```
Export a preset from a configured project with `python3 <plugin>/scripts/setupctl.py export-preset team.json`.

## Quick or full

After the language, the first setup of a project that has code asks one more thing: **Quick** or **Full**.

- *Quick* asks four more questions in one table: branching, where tickets are, whether AI may be mentioned in the repository, and how the work history is kept. Everything else comes from the source or from safe defaults: push and merge requests ask first, Claude never commits by itself, the env guard and the secret scan are on, no specialist agents and no extra skills. The review lists the defaults that were used before anything is written.
- *Full* asks about 30 questions, adding permissions, specialist agents, skills, documents and architecture.

After a quick setup, `/keel:setup` → **Edit part** opens any part again. An empty folder always gets the full questions, because there is no source to read.

## What it writes

Depending on your answers:

```
<root>/
├── CLAUDE.md                  short entry point (<150 lines) with @imports
├── .mcp.json                  official remote MCP servers (Jira/Atlassian, GitLab, GitHub, Linear), OAuth, no tokens
├── .claude/
│   ├── settings.json          permissions allow/ask/deny, hooks, attribution, enabledPlugins
│   ├── CONTEXT.md  GIT.md  WORKLOG.md  DOCKER.md  ARCHITECTURE.md
│   ├── DOCS.md                synthesis + catalogue of the project's own documents (source of truth)
│   ├── rules/                 security, language, no-ai-attribution, workflow, <repo>-conventions (path-scoped)
│   ├── agents/                explorer (haiku), planner (opus), coder (sonnet), reviewer, doc-writer
│   │                          + the specialists you pick for analysis, spec, development, review and test
│   ├── skills/                /start-task (plan mode), /finish-task, /sync-context, /view-history
│   │                          + only if you pick them: curated skills from Matt Pocock, superpowers, frontend-design, Motion
│   ├── THIRD-PARTY-NOTICES.md licence notices for the copied skills, if any
│   ├── memories/ plans/ …     work history and backlog as markdown (a database instead, if you choose that)
│   ├── decisions/ docs/       only if you turn on ADRs or move loose documents there
│   └── keel/                  everything keel needs for itself, in one folder:
│       ├── hooks/             .env guard, secret scan (gitleaks or built-in), SessionStart, ticket detection, Stop reminder
│       ├── memdb/             keel-memory: SQLite FTS5 index + MCP server + history viewer
│       ├── codemap/           optional: function-level code map over graphify
│       ├── templates/         memory and plan templates
│       └── setup/             answers.json, state.json (resume, upgrade, status)
└── <repo>/CLAUDE.md           per-repo commands and convention link
```

## Language first

The very first question, in English so anyone can answer it, picks the language. It is pre-selected from your system locale. Every later question, message and generated doc uses that language. English and Vietnamese templates are built in. Any other language can be typed: Claude talks in it and the docs stay in English. Docs inside the repo can use a different language from the chat.

## Your documents come first

Setup inventories the docs already in the project: README, CONTRIBUTING, ARCHITECTURE, `docs/`, `wiki/`, `adr/`, `specs/`, OpenAPI files, and `.docx/.pptx/.xlsx/.pdf` (Office text is extracted with the stdlib). Claude reads the most useful ones and writes `.claude/DOCS.md`: a synthesis that cites its sources, contradictions it found, and a catalogue of every document. `CONTEXT.md`, `ARCHITECTURE.md` and the drafts take facts from those docs before guessing from code. Files that look sensitive (contracts, quotes, payroll, IDs) are used only for scope, never for personal or financial details. Trust order: source docs → previous setup → code.

## Learns from what exists

Git questions recommend the branching, naming and commit style the repos already use, with evidence. A previous setup is compared with the new one, and its useful agents, skills, rules, memories, worklog and permissions are carried over. A previous setup can be an old `.claude.bk`, an unmanaged `.claude/`, `AGENTS.md`, `.cursorrules` and so on, plus its git history. Stale parts are dropped, and the key notes and history land in `CONTEXT.md`.

## Completes itself from the source

Tool versions, key libraries, extra commands, env sample files (key names only), migrations, API specs, CI and compose services are detected and written into `CONTEXT.md`. Before the review, Claude checks which sections are still empty and fills those the source can answer.

## Plans the source code when there is none yet

If no repo has code (an empty folder, or repos holding only a README), setup offers to plan the source first. For each part (backend, web, mobile, shared) it asks:

- language and framework (Django, FastAPI, Flask, NestJS, Express, Next.js, React, Vue…);
- package manager, and runtime and framework versions;
- folder structure, test framework and linter;
- ORM, database, API style and auth;
- extra libraries, and Docker.

The answers become concrete commands: the official generator, one install command per dependency group, and the structure folders. You confirm them before anything runs, and an existing empty repo is filled without overwriting its files. A Sonnet subagent then writes the starter code: config from env, a health route, an example module, a passing test and the lint setup. After that comes the first commit, then a rescan. The repo conventions are derived from that skeleton, and the choices are kept in `scaffold-spec.md`.

## Backs up a hand-made `.claude/` first

If the project already has a `.claude/` that keel did not create, setup first offers a full copy to `.claude.bk-<timestamp>/` (secrets such as `settings.local.json` are not copied). On a git root it is hidden via `.git/info/exclude`. A `.claude/` that keel manages is never asked about again.

## Tidies the old `.claude/` into the new one

Documents you kept inside `.claude/` (`CONTEXT.md`, `NOTES.md`, `docs/`…) are read in full and integrated into keel's files; long references and PDFs move to `.claude/docs/source/`. In database mode, existing memories, plans and worklogs are imported into `history.db` and read back. The old files are then removed, under these rules:

- without another question only if a byte-identical copy is in the pre-setup backup (`.claude.bk-*`) and git does not track the file; otherwise setup asks first;
- everything removed is also copied to `.claude/.backup/<timestamp>/`; undo with `/keel:setup-reset --restore <timestamp>`;
- a document that was not integrated, or changed since the review, stays. The review lists links and commands of the old document that no new file contains.

## Optional clean-up of loose docs

If a `docs/`-style folder sits at the root outside every git repo and has been synthesised, setup offers to **move** it into `.claude/docs/source/` (default), keep it, or delete it. This runs as a separate post-apply step with a dry run first and a backup in `.claude/.backup/docs-<ts>/`. Folders inside a repo are never touched.

## Never overwrites silently

Existing `settings.json` and `.mcp.json` are merged: your entries stay, and what you removed or moved does not come back with an update. An existing `CLAUDE.md` gets a managed block. Name clashes offer rename (`pk-<name>`), skip or replace. Every change is backed up to `.claude/.backup/<timestamp>/`.

## Respects your edits

Files are tracked by hash. If you edited a generated file and the template changed, you choose *keep mine*, *use new* or a *3-way merge*.

## An update asks only what is new

After a plugin update, `/keel:setup` keeps every earlier answer and asks only questions that did not exist before, or whose choices really changed. For the agents it offers just the new ones. Everything is asked again only after `/keel:setup-reset` or "Start over".

## Undo and reset

`/keel:setup-reset` removes what setup generated, after a backup with a timestamp. Memories, plans, the backlog, the worklog and `settings.local.json` stay unless you ask otherwise. It takes `--dry-run` (only show), `--include-workdata` (also the history) and `--restore <timestamp>` (put a backup back).

## Never touches user-level config

Only files inside the project folder are written. Git identity is set with `--local` only.
