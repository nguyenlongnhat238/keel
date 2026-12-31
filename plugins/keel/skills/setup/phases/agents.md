# Phase guide: agents & plugins

Before asking, print this table in the chosen language:

| Stage | Agent | Suggested model | What it is for |
|---|---|---|---|
| Analysis | `explorer` | haiku | Find files, symbols, usages; fast and cheap |
| | `code-analyst` | sonnet | How a feature works end to end: data, flow, states, traps |
| | `impact-analyst` | sonnet | What a change breaks, across every repo, and the rollout |
| Spec & plan | `spec-writer` | sonnet | Vague ticket → scope, rules, acceptance criteria, open questions |
| | `business-analyst` | sonnet | Business rules from code as Given/When/Then; ticket against code |
| | `planner` | opus | Implementation plan, called once per task |
| | `plan-critic` | sonnet | Challenges risky plans before approval |
| Development | `<stack>-engineer`, e.g. `nestjs-engineer` | sonnet | Code in a detected stack, with framework knowledge |
| | `coder` | sonnet | Everything else (scripts, glue) |
| | `debugger` | sonnet | Proves the root cause before any fix |
| | `code-simplifier` | sonnet | Refactoring without changing behaviour |
| | `upgrade-engineer` | sonnet | Framework and dependency upgrades |
| | `db-engineer` (database detected) | sonnet | Schema, zero-downtime migrations, slow queries |
| | `devops-engineer` (Docker or CI detected) | sonnet | Dockerfiles, compose, CI/CD |
| Review | `reviewer` | sonnet (opus for critical code) | General review of every non-trivial diff, runs tests |
| | `failure-reviewer` | sonnet | Swallowed errors, half-done writes, retries, timeouts |
| | `contract-reviewer` (several repos or an API description) | sonnet | Producer against consumer, field by field |
| | `performance-reviewer` | sonnet | Queries, payloads, rendering at real data size |
| | `ui-reviewer` (web or mobile repo) | sonnet | States, forms, accessibility, responsive layout |
| | `security-auditor` | sonnet (opus before a release) | Untrusted input and access per object |
| Test | `test-engineer` | sonnet | Designs and writes tests, repairs flaky ones |
| | `test-reviewer` | sonnet | Untested behaviour and tests that cannot fail |
| | `acceptance-tester` | sonnet | Uses the feature for real, criterion by criterion |
| Docs | `doc-writer` | haiku | Docs, worklog, commit messages |

Print only the rows that apply to this project (`questions` offers only those). On an upgrade where Q29 is already answered, print only the rows being asked about.

- **Q29**: if the user picks "adjust models", ask in chat for `agent=model`, `agent=effort` or `agent=model/effort` pairs. Valid models are opus, sonnet, haiku and inherit; efforts are low, medium, high, xhigh and max. Send them as `@@ text agents.models`, e.g. `reviewer=opus/high, doc-writer=sonnet`.
  - Default effort: `explorer` and `doc-writer` low, `planner` high, everyone else medium, whatever the session uses.
  - With agents on, setup also sets `CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS=1` in the project's `.claude/settings.json`: the built-in `Explore` and `Plan` agents run on the session's model, and `explorer` and `planner` replace them. Mention it in the review.
- **Q29c–Q29g (specialists, one question per area)**: **opt-in**. An agent is created only when the user picks it; "(Recommended)" is advice, not a pre-selection. Never add one the user did not choose, and do not talk them into all of them: every agent costs a little context in each session. Nothing picked → send `@@ answer <id>` with `none` (`@@ skip` would keep an earlier choice). "All" is accepted as text.
  - Name the engineers this project would get (the option lists them). Every agent name above is a key for `agents.models`; `engineer` stands for all stack engineers.
  - When a later keel version brings new agents, or the project gains a database, Docker or a web app, only the new options are asked, and earlier choices stay on.
- **Q28 / Q28b / Q28c (skills and plugins)**. Skills belong to the project: they are **copied into `.claude/skills/`**, never installed at user level, so every project has its own set. All are **opt-in** like the specialists: no pack is pre-selected, and nothing picked → `none`. Skills chosen earlier stay until the user takes them out; then the next `apply` removes the copies (see `retired` in the review).
  - `superpowers`, `frontend-design` and the Matt Pocock groups are bundled, curated copies (licences in `THIRD-PARTY-NOTICES.md`). If both Pocock "Debug & TDD" and superpowers are chosen, only one debugging and one TDD skill are copied.
  - Q28c (Motion's `animate` skill) is asked only when the project has a web part. It is guidance: the `motion` package (`motion-v` for Vue) is added only when a task needs it and the user agrees.
  - LSP servers and `code-review` + `security-guidance` are not skills (language servers, hooks, commands). They only work as plugins, so they are enabled for this project only (`enabledPlugins` in `.claude/settings.json`). LSP needs its language-server binary.
  - **Another plugin typed under Other**: run `skill-import <name>` (dry run). It lists the plugin's skills, the scripts inside them, its licence and any `plugin_only_parts`.
    - It has skills → recommend copying them: send `@@ text skills.import` = the names, comma-separated. The copy happens after `apply`, as a post action. If `plugin_only_parts` is not empty, say what will be missing, and ask whether they prefer the full plugin.
    - No skills → it stays a project-scope plugin.
  
  Say that third-party skills and plugins are not vetted by Anthropic; the user should look at what they contain.

- **Q35 (code map)**: print `explain` first. No option is marked as recommended: in one line, say which fits this project, from the number of code files and repos (`git ls-files | wc -l` per repo is enough). Installing graphify comes later, as a post action with its own confirmation. If the project already has graphify's own setup (`graphify-out/`, a `## graphify` section in `CLAUDE.md`, `graphify hook-guard` in `settings.json`), say that both would run side by side and suggest `graphify claude uninstall --project` to the user; do not run it.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
