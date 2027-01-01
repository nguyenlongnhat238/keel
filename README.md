<p align="center"><img src="plugins/keel/.claude-plugin/icon.png" width="128" alt="keel"></p>

<h1 align="center">keel</h1>
<p align="center"><b>Lay the keel of every project.</b><br>A Claude Code plugin that gives a project a complete, careful <code>.claude/</code> setup in a few minutes.</p>

<p align="center">
<a href="https://github.com/nguyenlongnhat238/keel/actions/workflows/ci.yml"><img src="https://github.com/nguyenlongnhat238/keel/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
<a href="https://github.com/nguyenlongnhat238/keel/releases/latest"><img src="https://img.shields.io/github/v/release/nguyenlongnhat238/keel" alt="Release"></a>
<a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

Open Claude Code in your project folder (one repository, several side by side, or an empty folder) and type `/keel:setup`. keel reads the code and the documents, asks a few questions, shows every file it wants to write, and writes them once you agree.

<p align="center"><img src="docs/images/setup.gif" width="820" alt="A quick setup in Claude Code: a few short answers, then Claude shows what it will write and asks before writing"></p>

<p align="center"><sub>A real session on a sample project, waiting times cut.</sub></p>

## Why

**Secrets stay where they are.** Claude cannot read the values in your `.env` files the usual ways, and a commit or push that contains a secret is stopped before it leaves your machine. The check also knows the values of your own `.env` files, whatever name they have in the code. Push, merge requests and `sudo` always ask. → [Security](docs/security.md)

**Claude remembers the project.** Decisions, plans, finished work and the backlog are kept and found again by themselves: mention a ticket or an old topic, and Claude sees what was done. You browse the same history with `/view-history`, and can share it with your team. → [Work history](docs/history.md)

**Several repositories are one project.** Each repository keeps its own commands, conventions and branches, and Claude knows how they belong together. Cheap models explore, strong ones plan. → [Agents, tickets and skills](docs/agents-and-skills.md)

<p align="center"><img src="docs/images/history.png" width="820" alt="The history page: entries by type, activity over a year, and the backlog"></p>

## Install

You need Claude Code, Python 3.8 or later and git. Linux and macOS are supported; native Windows is experimental ([details](docs/windows.md)).

```
/plugin marketplace add nguyenlongnhat238/keel
/plugin install keel@keel
```

## Your first setup

```
/keel:setup
```

1. Pick the language: English, Vietnamese, or type another one.
2. Pick **Quick**: four more questions (branching, tickets, AI footprint, history). *Full* asks about 30.
3. Claude fills in the project summary, architecture and conventions from the source.
4. Check the list of files and the differences, then approve. What you already had is merged or backed up, never overwritten silently.
5. Start a new session. From now on, say "start LMS-42" or just describe the task.

Setup reads a lot, so the newest Opus at high effort does it best: `claude --model opus --effort high`.

## Commands

| Command | What it does |
|---|---|
| `/keel:setup` | Creates the setup. Run it again to continue, edit a part, upgrade or start over. |
| `/keel:setup-status` | Shows what is set up, which files were changed or are missing, and what does not work. |
| `/keel:setup-reset` | Removes what setup wrote, or restores a backup. Your history and `settings.local.json` stay. |
| `/keel:update` | Shows what is new in keel and the tools it uses, and updates what you pick. |

In a project that is set up: `/start-task`, `/finish-task`, `/sync-context` and `/view-history`.

## What it does not do

- It is **not a sandbox**. The hooks stop common ways to read `.env` values or commit secrets. Scripts, encoded commands or `--no-verify` can get past them. [What still gets through](docs/security.md)
- It has no telemetry and sends nothing about you or your project, unless you share the history with your team; then it goes to your own database. What it downloads, and when, is in the [plugin's README](plugins/keel/README.md#what-it-runs-reads-and-writes).
- It writes only inside the project folder, never into your user settings.

## More

| | |
|---|---|
| [Setup in detail](docs/setup.md) | quick and full, what is written, existing setups, new projects, team presets |
| [Security](docs/security.md) | env guard, secret scan, credentials, no AI footprint |
| [Work history and backlog](docs/history.md) | files or database, search, backlog, the history page |
| [Agents, tickets and skills](docs/agents-and-skills.md) | specialist agents, models, Jira, GitLab, GitHub, Linear |
| [Code map](docs/code-map.md) | which function calls which, across repositories |
| [Updating](docs/updating.md) | new versions, the notice, upgrading a project |
| [Windows and macOS](docs/windows.md) | what you need, what is different |
| [Contributing](CONTRIBUTING.md) | tests, adding a stack, releases |

Supported stacks: Django, FastAPI, Flask, NestJS, Express, Next.js, React, Vue, Spring Boot, .NET, Go, Laravel, Flutter, and plain Node or Python. Another one is a single JSON file: [add yours](CONTRIBUTING.md#add-a-stack).

## License

[MIT](LICENSE)
