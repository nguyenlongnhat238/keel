# Phase guide: agents & plugins

Before asking, print this table in the chosen language:

| Task | Agent | Suggested model | Why |
|---|---|---|---|
| Planning / architecture | `planner` | opus | Deep reasoning, called once per task |
| Coding in a detected stack | `<stack>-engineer`, e.g. `nestjs-engineer` | sonnet | Framework knowledge + this project's paths, commands, conventions |
| Other coding (scripts, CI, infra) | `coder` | sonnet | Good balance of quality and cost |
| Explore / search code | `explorer` | haiku | Fast, cheap, read-only tools |
| Code review | `reviewer` | sonnet (opus for critical code) | Careful reading, runs tests, never edits |
| Bugs with an unclear cause | `debugger` | sonnet | Reproduces and proves the cause before any fix |
| Test design, flaky tests | `test-engineer` | sonnet | Risk-based tests that can really fail |
| Auth, input, payments, personal data | `security-auditor` | sonnet (opus before a release) | Traces untrusted input and access per object |
| Schema, migrations, slow queries | `db-engineer` (when a database is detected) | sonnet | Zero-downtime migrations, query plans |
| Docs / worklog / commit message | `doc-writer` | haiku | Cheap text work from given facts |

- **Q29**: if the user picks "adjust models", ask in chat for `agent=model` pairs. Valid models are opus, sonnet, haiku and inherit. Send them as `texts["agents.models"]`, e.g. `reviewer=opus, doc-writer=sonnet`.
- **Q29c (specialists)**: name the engineers this project would get (one per detected stack in `scan.repos[*].stack`). Model keys for `agents.models`: `engineer` (all stack engineers), `debugger`, `test-engineer`, `security-auditor`, `db-engineer`.
- **Q28 / Q28b (skills and plugins)**. Skills belong to the project: they are **copied into `.claude/skills/`**, never installed at user level, so every project has its own set.
  - `superpowers`, `frontend-design` and the Matt Pocock groups are bundled, curated copies (licences in `THIRD-PARTY-NOTICES.md`). If both Pocock "Debug & TDD" and superpowers are chosen, only one debugging and one TDD skill are copied.
  - LSP servers and `code-review` + `security-guidance` are not skills (language servers, hooks, commands). They only work as plugins, so they are enabled for this project only (`enabledPlugins` in `.claude/settings.json`). LSP needs its language-server binary.
  - **Another plugin typed under Other**: run `skill-import <name>` (dry run). It lists the plugin's skills, the scripts inside them, its licence and any `plugin_only_parts`.
    - It has skills → recommend copying them: send `texts["skills.import"]` = the names, comma-separated. The copy happens after `apply`, as a post action. If `plugin_only_parts` is not empty, say what will be missing, and ask whether they prefer the full plugin.
    - No skills → it stays a project-scope plugin.
  
  Say that third-party skills and plugins are not vetted by Anthropic; the user should look at what they contain.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
