# keel

keel sets up Claude Code for a project. `/keel:setup` scans one or several git repositories under a folder, asks grouped questions and writes a reviewed `.claude/` setup: `CLAUDE.md`, rules, permissions, security hooks, subagents, skills and a searchable work history. It is for developers and teams who want the same careful setup in every project. The quick setup asks six short questions; every other choice has a safe default that you can change later. Questions and docs come in English or Vietnamese.

## Requirements

Claude Code, Python 3.8+ (standard library only) and git, on Linux, macOS or Windows. Windows is new and needs [Git for Windows](https://git-scm.com/download/win), because the hooks run in its Bash. [gitleaks](https://github.com/gitleaks/gitleaks) is optional; without it a built-in secret scanner runs.

## Install

```
/plugin marketplace add nguyenlongnhat238/keel
/plugin install keel@keel
```

or from the plugin directory of Claude, when it is listed there.

- `/keel:setup`: create, continue, edit or upgrade the setup
- `/keel:setup-status`: read-only state, validation and backups
- `/keel:setup-reset`: remove what setup generated, or restore a backup
- `/keel:update`: check keel, graphify, gitleaks and imported skills for new versions, and update what you pick

## What it runs, reads and writes

- **Runs:** a local Python helper and git. Your answers are saved in `.claude/keel/setup/` as you go; generated files are written only after you confirm.
- **Writes:** `.claude/`, `CLAUDE.md`, `.mcp.json` and git ignore entries in the project; with your approval also local git config, branches and `pre-commit` and `pre-push` hooks. Changed files are first copied to `.claude/.backup/<timestamp>/`.
- **Permissions:** merges allow, ask and deny rules into `.claude/settings.json` and keeps yours. Push, merge requests and `sudo` always ask.
- **Hooks (project level):** env-file guard before tool calls, and a secret scan before a commit, a push or files sent through an MCP server (it compares with the values of your `.env` files on your machine and never prints them); optionally session summary, ticket and history lookup, a worklog reminder, and a notice of a new keel version.
- **`keel-memory`:** an optional local stdio MCP server over your project history and backlog, pre-approved in the project settings; a hook lets its five tools, and no others, run without a question in plan mode too. No network, unless you share the history (below); `/view-history` opens a read-only page on `127.0.0.1` with the history and the project's Markdown files.
- **Reads outside the project:** the folder-trust flag in `~/.claude.json`, the list of installed plugins and the version of keel in it, and installed marketplaces when you import or update a skill.
- **Network, only if you choose it:** package downloads when scaffolding a new app (npm, uv, Composer and similar), plugin or skill downloads, the optional graphify tool, and remote MCP servers for Jira, GitLab, GitHub, Linear or Trello. The update notice reads the newest version number and changelog of keel from GitHub at most once a day, and `/keel:update` asks GitHub and PyPI when you run it; neither sends anything about your project.
- **Team history, off by default:** in database mode you can share the work history through a PostgreSQL database of your own. Then new history entries (title, text, tickets, dates and your git name) go to that database and nowhere else, with known kinds of secrets masked first. Earlier entries are sent only after you have seen the list. You write the connection into `.claude/settings.local.json`; the password is never printed. This needs `psycopg`, downloaded from PyPI after you agree.

keel sends no telemetry. The author of keel receives nothing.

## Limits

The hooks block common ways of reading `.env` values and committing secrets. They reduce risk but are not a sandbox: scripts, shell variables or encoded commands can get past them.

## License

MIT. Bundled skills keep their own licenses: [mattpocock/skills](https://github.com/mattpocock/skills) (MIT), [obra/superpowers](https://github.com/obra/superpowers) (MIT), [Motion](https://github.com/motiondivision/ai-kit) (MIT) and Anthropic's [frontend-design](https://github.com/anthropics/claude-plugins-official) (Apache-2.0).
