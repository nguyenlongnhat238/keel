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
| `/keel:setup-reset` | Removes what setup generated, after a timestamped backup. Keeps memories, plans, backlog, worklog and `settings.local.json` unless asked. Supports `--dry-run`, `--include-workdata` and `--restore <ts>`. |

Generated (depending on your answers):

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

## Principles

- **Your documents come first.** Setup inventories the docs already in the project: README, CONTRIBUTING, ARCHITECTURE, `docs/`, `wiki/`, `adr/`, `specs/`, OpenAPI files, and `.docx/.pptx/.xlsx/.pdf` (Office text is extracted with the stdlib). Claude reads the most useful ones and writes `.claude/DOCS.md`: a synthesis that cites its sources, contradictions it found, and a catalogue of every document. `CONTEXT.md`, `ARCHITECTURE.md` and the drafts take facts from those docs before guessing from code. Files that look sensitive (contracts, quotes, payroll, IDs) are used only for scope, never for personal or financial details. Trust order: source docs → previous setup → code.
- **Optional clean-up of loose docs.** If a `docs/`-style folder sits at the root outside every git repo and has been synthesised, setup offers to **move** it into `.claude/docs/source/` (default), keep it, or delete it. This runs as a separate post-apply step with a dry run first and a backup in `.claude/.backup/docs-<ts>/`. Folders inside a repo are never touched.
- **Backs up a hand-made `.claude/` first.** If the project already has a `.claude/` that keel did not create, setup first offers a full copy to `.claude.bk-<timestamp>/` (secrets such as `settings.local.json` are not copied). On a git root it is hidden via `.git/info/exclude`. A `.claude/` that keel manages is never asked about again.
- **Tidies the old `.claude/` into the new one.** Documents you kept inside `.claude/` (`CONTEXT.md`, `NOTES.md`, `docs/`…) are read in full and integrated into keel's files; long references and PDFs move to `.claude/docs/source/`. In database mode, existing memories, plans and worklogs are imported into `history.db` and read back. The old files are then removed, under these rules:
  - without another question only if a byte-identical copy is in the pre-setup backup (`.claude.bk-*`) and git does not track the file; otherwise setup asks first;
  - everything removed is also copied to `.claude/.backup/<timestamp>/`; undo with `/keel:setup-reset --restore <timestamp>`;
  - a document that was not integrated, or changed since the review, stays. The review lists links and commands of the old document that no new file contains.
- **Completes itself from the source.** Tool versions, key libraries, extra commands, env sample files (key names only), migrations, API specs, CI and compose services are detected and written into `CONTEXT.md`. Before the review, Claude checks which sections are still empty and fills those the source can answer.
- **Plans the source code when there is none yet.** If no repo has code (an empty folder, or repos holding only a README), setup offers to plan the source first. For each part (backend, web, mobile, shared) it asks:
  - language and framework (Django, FastAPI, Flask, NestJS, Express, Next.js, React, Vue…);
  - package manager, and runtime and framework versions;
  - folder structure, test framework and linter;
  - ORM, database, API style and auth;
  - extra libraries, and Docker.

  The answers become concrete commands: the official generator, one install command per dependency group, and the structure folders. You confirm them before anything runs, and an existing empty repo is filled without overwriting its files. A Sonnet subagent then writes the starter code: config from env, a health route, an example module, a passing test and the lint setup. After that comes the first commit, then a rescan. The repo conventions are derived from that skeleton, and the choices are kept in `scaffold-spec.md`.
- **Learns from what exists.** Git questions recommend the branching, naming and commit style the repos already use, with evidence. A previous setup is compared with the new one, and its useful agents, skills, rules, memories, worklog and permissions are carried over. A previous setup can be an old `.claude.bk`, an unmanaged `.claude/`, `AGENTS.md`, `.cursorrules` and so on, plus its git history. Stale parts are dropped, and the key notes and history land in `CONTEXT.md`.
- **Searchable work history, stored the way you choose.** Setup prints a comparison table, then asks how memories, plans, the worklog and the backlog are kept:

  | | Files + SQLite index (default) | SQLite database | Files only |
  |---|---|---|---|
  | Stored in | `.claude/memories/`, `plans/`, `backlog/`, `WORKLOG.md` | `.claude/data/history.db` (gitignored) | `.claude/memories/`, `plans/`, `backlog/`, `WORKLOG.md` |
  | Claude writes with | MCP `memory_save` / `memory_update` (creates the `.md` file) | MCP `memory_save` / `memory_update` | markdown files (Claude Code asks each time) |
  | Claude searches with | MCP `memory_search` (ranked, keyword/ticket/date) | MCP `memory_search` | Grep |
  | You browse with | the files, or `/view-history` | `/view-history` | the files |
  | Strength | Reviewable in MRs, `git diff`, shared through git, cheap to search | Tidy `.claude/`, no file clutter, structured | Nothing extra that can break |
  | Limit | File count grows | Local only: the team sees it only via `export`; no hand edits; back the file up | Slower and costlier as history grows |

  Search goes through the bundled `keel-memory` MCP server (stdio, stdlib only, no network), using a SQLite FTS5 index in `.claude/.cache/` that refreshes itself on every query. Accents are optional, so `thoi gian` finds `thời gian` and `diem` finds `điểm`. Secrets are redacted before anything is indexed or saved. Architecture decisions (`decisions/`) are always files. CLI: `python3 .claude/keel/memdb/keel_memdb.py search <words> [--ticket X] [--since YYYY-MM-DD]`, plus `save` and `update` (both take `--keywords "a, b"`). Database mode adds `export` (markdown into `.claude/export/<timestamp>/`). When you switch to database mode, the existing files are imported (see the tidy rules above).

  **Finding things again.** A whole question works as well as keywords. An entry ranks higher the more of the words it has, and each hit says which words it lacks. `QuizTimer` finds "quiz timer", `uploads` finds "upload", a misspelled word falls back to the closest one in the history (and says so), and a ticket is matched whole: `LMS-4` is not `LMS-41`, and `#123` / `!45` work too. Search matches words, not meaning, so each entry Claude saves carries a `Keywords:` line with synonyms, the terms in the other languages you use, error texts and file names. Entries written before 0.13 have no such line until someone adds it (`memory_update` with `keywords`, or by hand in the file). When a new entry is about the same topic as an earlier one, the save result names that one.

  **Backlog.** Work for later is kept in the same place, as entries of kind `backlog` with a priority. Say "add this to the backlog" or "what is left to do?"; the most urgent items are also named when a session starts. When an item is finished (or dropped), `memory_update` with `done=true` turns that same entry into a memory: the result on top, the original request below, dated the day it was finished. Search marks open items "not done yet", and saving a memory or plan about the same ticket or topic points at the item so that it gets closed. An existing `.claude/backlog/` or `.claude/BACKLOG.md` is picked up as it is: files with `Status: done` count as memories, each other file is one item, and database mode imports them. In database mode the backlog stays on your machine; choose files if the team should share it through git. CLI: `save --kind backlog`, `search --kind backlog`, `update <id> --done`.

  **It works by itself, without questions.** The server and all its tools are approved in the project's `.claude/settings.json`, its tools are always loaded, and a prompt about something the project has dealt with before gets the matching history entries attached automatically (at most three titles, each once per session). One condition is outside keel's control: Claude Code ignores a project's allow rules until you trust that folder. Run `claude` in it once and choose "Yes, I trust this folder"; trusting a parent folder does not count. Setup and `/keel:setup-status` tell you when this is missing. To turn the automatic lookup off, set `"history_recall": {"enabled": false}` in `.claude/keel/hooks/keel-hooks.json`.

  The history tools never wait for you: the server is pre-approved in the project's `.claude/settings.json`, its five tools are allowed, and a hook (`memory_allow.py`) approves exactly these five in plan mode too, saving included. They work as soon as you trust the folder. To be asked anyway, put a tool under `permissions.ask`, e.g. `mcp__keel-memory__memory_save`.
- **Optional code map: which function calls which.** Off unless you choose it. keel uses [graphify](https://github.com/Graphify-Labs/graphify) (Apache-2.0) to parse the code into a graph, and answers from it across every repository:

  ```
  python3 .claude/keel/codemap/codemap.py callers NAME [--depth N]   # also: callees NAME, def NAME, outline FILE, build, status
  ```

  - A static graph misses calls it cannot resolve, such as Celery's `task.delay()`, decorators and names in strings. `callers` therefore always adds a text search and lists what only that search found separately.
  - It works on code only: no AI calls, no API key, nothing sent. Graphs live compressed in `.claude/.cache/codemap/`, never inside a repo, and refresh on the first lookup after the code changes.
  - `explorer`, `code-analyst`, `impact-analyst` and `debugger` use it instead of grepping a name. It saves tokens when it means fewer files are read; against a single grep the difference is small, so it suits larger or multi-repo projects.
  - Each person needs `graphify` (`uv tool install graphifyy==0.9.138`, about 200 MB); setup asks before installing it. Without it, lookups fall back to the text search. keel does not run `graphify install`, which edits `CLAUDE.md` and adds its own hooks.
- **Browse the history yourself with `/view-history`.** It opens a local page over the database (or the files):
  - *Overview*: entries per day over the last 12 months, the backlog by priority, open to-dos collected from plans and memories, and the tickets worked on last.
  - *Reading*: an outline, details and keywords beside the text, code blocks with colours and a copy button, tables, callouts, to-do progress, links to entries of the same ticket and to entries that mention the same files.
  - *Finding*: type, ticket and date filters, accent-insensitive search with highlights, `"exact phrase"` and `-exclude`, sorting, keyboard keys (press `?`), and download of the filtered result.
  - *Documents tab*: the project's own Markdown, read-only: `CLAUDE.md`, what is in `.claude/` (rules, agents, skills, notes) and the `.md` files of each repository. Files git ignores, links to files outside the project and dependency folders are left out; secrets are masked; a file over 300 KB shows its beginning, and at most 800 files are listed.

  New entries appear while it is open. The page listens on `127.0.0.1` behind a random address, loads nothing from the internet and stops 15 minutes after you close it. `python3 .claude/keel/memdb/keel_memdb.py ui --static history.html` writes the history, without the Documents tab, as one file with the data inside.
- **Ticket-aware without commands.** When a prompt mentions a ticket id or link (Jira, GitLab, GitHub, Linear), a `UserPromptSubmit` hook injects related history from `keel-memory`, plus a pointer to the start-task flow. This happens once per ticket per session. Ticket prefixes are learned from git history, so `UTF-8` is never taken for a ticket. `/start-task` explores read-only, plans in real **plan mode** (approval via `ExitPlanMode`) and creates the branch only after approval.
- **Curated skills from [mattpocock/skills](https://github.com/mattpocock/skills) (MIT).** These are skills, not agents. They are copied into `.claude/skills/` in groups you choose (none by default; take a group out later and its untouched copies are removed), and the upstream commit is pinned in `THIRD-PARTY-NOTICES.md`:
  - *Debug & TDD*: `diagnosing-bugs`, `tdd`, `codebase-design` (which `tdd` refers to).
  - *Design & domain*: `grilling` (say "grill me"), `domain-modeling`, `codebase-design`, `improve-codebase-architecture`. Their glossary and ADRs map to `.claude/GLOSSARY.md` and `.claude/decisions/`.
  - *Handoff & research*: `handoff`, `research`, `prototype`, `writing-for-agents`.

  Skipped on purpose:
  - `code-review` clashes with the built-in `/code-review`.
  - `grill-me` and `grill-with-docs` only start `grilling`.
  - `to-spec`, `to-tickets`, `triage`, `wayfinder` and `implement-spec` need Matt's own tracker setup.
  - `pr` and `git-guardrails` overlap with keel's git flow and hooks.
  - Unfinished skills are left out.

- **Skills belong to the project, not to your user account.** Every skill is copied into `.claude/skills/`, so each project has its own set and teammates get it with the repo:
  - [obra/superpowers](https://github.com/obra/superpowers) (MIT): `verification-before-completion`, `requesting-code-review` (with the project's `reviewer` agent), `receiving-code-review`, `dispatching-parallel-agents`, plus `systematic-debugging` and `test-driven-development` when the Pocock *Debug & TDD* group is not chosen. Its planning and execution skills are left out because they keep their own plan files and commit on their own.
  - `frontend-design` by Anthropic (Apache-2.0), offered when there is a web repo.
  - `animate` by [Motion](https://github.com/motiondivision/ai-kit) (MIT), offered when there is a web part: when to use CSS or Motion, rules for React, Vue and plain JS, performance and reduced motion. It does not install the `motion` package. Motion's other skills need its MCP server or a paid account and are left out.
  - Any other marketplace plugin you type: `skill-import` lists its skills, scripts and licence, then copies them after your confirmation.

  Language servers, hooks and commands are not skills and only run as plugins. Those are installed at project scope, enabled for this project only.
- **Never overwrites silently.** Existing `settings.json` and `.mcp.json` are merged: your entries stay, and what you removed or moved does not come back with an update. An existing `CLAUDE.md` gets a managed block. Name clashes offer rename (`pk-<name>`), skip or replace. Every change is backed up to `.claude/.backup/<timestamp>/`.
- **An update asks only what is new.** After a plugin update, `/keel:setup` keeps every earlier answer and asks only questions that did not exist before, or whose choices really changed. For the agents it offers just the new ones. Everything is asked again only after `/keel:setup-reset` or "Start over".
- **Respects your edits.** Files are tracked by hash. If you edited a generated file and the template changed, you choose *keep mine*, *use new* or a *3-way merge*.
- **Never touches user-level config.** Only files inside the project folder are written. Git identity is set with `--local` only.
- **Security enforced by hooks, not just words.** A hook blocks the usual ways of reading `.env` values, including wildcards and recursive searches; key names stay available via `.claude/keel/hooks/env-keys.sh`. This lowers the risk but is not a sandbox: scripts, shell variables or encoded commands can still get past it. `sudo`, push and MR/PR always ask.
- **Credentials in `.claude/settings.local.json`, as text or JSON.** Claude never sees the values, but can use them in commands:

  ```json
  {"env": {"GITLAB_TOKEN": "…", "IDP_TESTING": {"username": "…", "password": "…", "host": "…", "folder": "…"}}}
  ```

  - *Text* works as Claude Code does it: `$GITLAB_TOKEN`. *JSON*: every field becomes a variable, such as `$IDP_TESTING_HOST` and `$IDP_TESTING_PASSWORD`; `$IDP_TESTING` is the whole object, for `jq`. Claude Code alone would pass the text `[object Object]`.
  - `.claude/keel/hooks/env-keys.sh .claude/settings.local.json` lists the names and which values are empty.
  - A secret in the output of a command is replaced by its name, as in `[hidden: $IDP_TESTING_PASSWORD]`. Secrets are recognised by their name (password, token, secret, key…) or as a long random text; a host or a user name stays readable. Not covered: a command that fails, and a value that is encoded or shorter than 6 characters.
  - Start a new session after adding the first JSON value; later edits work at once. The variables exist in Bash commands only, not in `.mcp.json` or in PowerShell.
- **Secrets and `.env` files stay out of the repository.** Before Claude runs `git commit` or `git push`, or sends files through an MCP server, a hook looks at what would go in:
  - *What it looks for*: env files and other files that hold secrets (`*.p12`, `.netrc`, `*.tfstate`…), known kinds of keys (AWS, GitHub, GitLab, Slack, Stripe, OpenAI, Anthropic, Google, npm…), passwords in code, URLs and headers, and **the values of your own `.env` files and of `env` in `settings.local.json`**, under any name and in base64. Those are compared on your machine and never printed; a finding names only the key. If [gitleaks](https://github.com/gitleaks/gitleaks) is installed, its rules are added.
  - *What it looks at*: `git add . && git commit` is played through on a copy of the index first, so the check sees what the commit will contain. A push is checked commit by commit, for every branch and tag it sends and for that remote: a secret that was added and removed again is still in the history.
  - *For people too*: answer Yes to the git hooks question and the same check runs as `pre-commit` and `pre-push` in each repository, for your terminal, IDE and scripts. This is the stronger net, so it is worth having.
  - *False alarm?* Each finding has an id. Add it to `"secret_scan": {"allow": ["<id>"]}` in `.claude/keel/hooks/keel-hooks.json`, or leave files out of the content check with `"allow_paths": ["tests/fixtures/*"]`. `"compare_env": false` stops the comparison with your `.env` files.
  - *What still gets past it*: without the git hooks, a script or `make release` that commits by itself; `git commit --no-verify`; a secret that is encrypted, split up or an ordinary word; pictures and archives. Turn on push protection or secret detection on GitHub or GitLab as well, and replace any secret that was ever pushed.
- **Optional "no AI footprint" mode.** It turns off attribution, adds a rule against mentioning AI anywhere in the repo, and hides `.claude/` via `.git/info/exclude` instead of `.gitignore`.
- **Specialist, cost-aware subagents.** haiku explores, opus plans once, sonnet does the specialist work, and the main session decides. Each detected stack gets its own engineer (`nestjs-engineer`, `django-engineer`, `nextjs-engineer`…). Its prompt combines a knowledge pack on that framework's production failure modes with this project's paths, commands, versions, libraries and conventions. The reviewer checks diffs against the same failure lists. The others are **opt-in**: setup asks about each one by area, recommends a few based on your project, and creates only those you pick:

  | Stage | Agents |
  |---|---|
  | Analysis | `code-analyst`, `impact-analyst` |
  | Spec | `spec-writer`, `business-analyst`, `plan-critic` |
  | Development | `debugger`, `code-simplifier`, `upgrade-engineer`, `db-engineer`¹, `devops-engineer`¹ |
  | Review | `failure-reviewer`, `performance-reviewer`, `contract-reviewer`¹, `ui-reviewer`¹, `security-auditor` |
  | Test | `test-engineer`, `test-reviewer`, `acceptance-tester` |

  ¹ Offered only when the project has a database, Docker or CI, several repos or an API description, or a web or mobile app.

  `/start-task` calls the chosen analysts and `spec-writer` when a ticket needs them, and `plan-critic` for risky plans. `/finish-task` adds only the chosen reviewers whose area the diff touches. Model and effort are adjustable per agent (`reviewer=opus/high`); by default `explorer` and `doc-writer` run at low effort, `planner` at high and the others at medium, whatever your session uses. Claude Code's built-in `Explore` and `Plan` agents would run on your session's model, so setup switches them off for the project and `explorer` and `planner` take over, in plan mode as well. While agents run, `/tasks` shows each one with its model and effort. Several roles were inspired by Anthropic's [official plugins](https://github.com/anthropics/claude-plugins-official) (`feature-dev`, `pr-review-toolkit`, `code-modernization`); the prompts are keel's own.
- **Language first.** The very first question, in English so anyone can answer it, picks the language. It is pre-selected from your system locale. Every later question, message and generated doc uses that language. English and Vietnamese templates are built in. Any other language can be typed: Claude talks in it and the docs stay in English. Docs inside the repo can use a different language from the chat.

## Install

Requirements: Claude Code, Python 3.8+ on `PATH` (stdlib only) and git. `gitleaks` is optional, and so is `graphify` (only for the code map).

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

### Update

```
/keel:update            # shows what is new and updates what you pick
/keel:update check      # only shows it
```

It covers keel itself, `graphify`, `gitleaks` and the skills you imported from other plugins, with what changed in each. An update of `graphify` is tried on a small sample first and goes back to the old version if the code map no longer works with it. The skills bundled with keel are updated by a new keel version.

Without the command (from a version before 0.13.1, which does not have it), run both lines in a shell, then `/reload-plugins` in an open session. The first line alone only refreshes the list of versions:

```bash
claude plugin marketplace update keel
claude plugin update keel@keel
```

After a new keel version, run `/keel:setup` in each project: it goes straight to the new questions and shows the changed files. A project set up with 0.12 or older also gets its keel folders moved into `.claude/keel/`; your own files stay where they are, and the whole step can be undone with `/keel:setup-reset --restore <timestamp>`. Teams that commit `.claude/` should update the plugin together: an older keel does not find the answers in the new place.

**Notice of a new version.** If you keep *Update notice* in the hooks question, a line appears at the start of a session when a newer keel exists, with its headline, or when the project was set up with another version. You see it, Claude does not, so it costs no tokens. For this it reads two public files of this repository on GitHub, in the background and at most once a day; nothing about you or the project is sent. Turn it off with `"update_notice": {"enabled": false}` in `.claude/keel/hooks/keel-hooks.json`; `DISABLE_AUTOUPDATER` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` stop the download too.

### Recommended model for setup: Opus 5.6, effort high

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
├── skills/            setup, setup-status, setup-reset, update (+ per-phase drafting guides)
├── scripts/           setupctl.py + keel/ package
├── questions/         bank.json
├── templates/         core/{en,vi}, agents, daily-skills, hooks, stacks/*.json, manifest.json
└── CHANGELOG.md       what /keel:update and the notice show
tests/                 unittest suites (setup lifecycle + hooks)
tools/vendor.py        maintainers: compare and refresh the bundled skills
```

Stack detection covers Django, FastAPI, Flask, NestJS, Express, Next.js, React and Vue (Vite), Spring Boot, .NET, Go, Laravel, Flutter and generic Node/Python. Each stack is a plain JSON file in `templates/stacks/` that lists its generators per package manager, runtime and framework versions, suggested libraries, the packages behind every choice, and the folders of each structure. Adding a stack needs no code.

## Development

```bash
claude --plugin-dir plugins/keel                       # load for one session
python3 tools/test.py                                  # all tests, in parallel
claude plugin validate plugins/keel
python3 tools/vendor.py check                          # do the bundled skills have a newer upstream?
```

A release needs three things: the new number in `plugin.json` and in `templates/manifest.json`, and a section `## x.y.z: headline` at the top of `plugins/keel/CHANGELOG.md`. Then tag the commit `vx.y.z` and publish that section as a GitHub release. After a change to the graphify version in `codemap.py`, compare the answers of the old and the new one on a real repository.

## License

[MIT](LICENSE)
