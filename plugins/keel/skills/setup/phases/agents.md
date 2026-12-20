# Phase guide: agents & plugins

Before asking, print this table in the chosen language:

| Task | Agent | Suggested model | Why |
|---|---|---|---|
| Planning / architecture | `planner` | opus | Deep reasoning, called once per task |
| Coding / implement | `coder` | sonnet | Good balance of quality and cost |
| Explore / search code | `explorer` | haiku | Fast, cheap, read-only tools |
| Code review | `reviewer` | sonnet (opus for critical code) | Careful reading, runs tests, never edits |
| Docs / worklog / commit message | `doc-writer` | haiku | Cheap text work from given facts |

- **Q29**: if the user picks "adjust models", ask in chat for `agent=model` pairs. Valid models are opus, sonnet, haiku and inherit. Send them as `texts["agents.models"]`, e.g. `reviewer=opus, doc-writer=sonnet`.
- **Q28 (public plugins)**: the options come from the `claude-plugins-official` marketplace:
  - `superpowers`: obra's skills for brainstorming, plans, TDD, debugging and review.
  - `mattpocock-skills`: general engineering skills. It currently has no TypeScript-specific skill.
  - LSP plugins for the detected stacks. Each needs its language-server binary.
  - `code-review` + `security-guidance`.
  
  The plugins are written to `enabledPlugins` in `.claude/settings.json`, so Claude Code offers to install them for everyone who opens the project. Say that third-party plugins are not vetted by Anthropic. The user should check them in `/plugin` before installing.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
