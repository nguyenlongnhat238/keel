# Changelog

`/keel:update` shows the sections newer than the installed version, and the notice at the start of a session shows the title of the newest one. Keep both short.

## 0.17.0: quick setup, Windows, and a history your team can share
- A first setup of a project with code now offers *Quick*: six short questions in all. The rest comes from the source and safe defaults, and you can open every part later.
- keel runs on Windows without WSL (experimental, needs Git for Windows) and is tested on Linux, macOS and Windows with every change.
- New question when your history is a database: share it with your team through your own PostgreSQL. Off unless you choose it; earlier entries stay private until you share them.
- Fixed: keel did not start on Python 3.8 to 3.11 since 0.14.0.
- Fixed: `/view-history` could take half a minute to start on a Mac.
- Fixed: two backups made in the same moment could replace each other.
- The update notice now reads released versions only, and keel installed from Claude's plugin directory is recognised.
- New README and a `docs/` folder. To help, see CONTRIBUTING.md.

## 0.16.0: JSON values in the env of settings.local.json
- `"IDP_TESTING": {"host": "…", "password": "…"}` now works: commands get `$IDP_TESTING_HOST`, `$IDP_TESTING_PASSWORD` and so on. Start a new session after adding the first one.
- `.claude/keel/hooks/env-keys.sh .claude/settings.local.json` lists the names, never the values.
- A secret from that file in the output of a command is shown as `[hidden: $NAME]`, and the commit check looks for it too.

## 0.15.0: Motion's animation skill for web projects
- New question for projects with a web part: copy Motion's own `animate` skill (CSS or Motion, React, Vue, plain JS, performance, reduced motion). Off unless you pick it; it does not install the `motion` package.

## 0.14.2: code review skills instead of grill-me
- superpowers now brings `requesting-code-review` next to `receiving-code-review`. It uses the project's `reviewer` agent.
- `grill-me` and `grill-with-docs` are gone; `grilling` stays and does the same when you say "grill me". `/keel:setup` removes untouched copies.
- The *Debug & TDD* group includes `codebase-design`, which `tdd` refers to.

## 0.14.1: history without questions in plan mode, upgrades that keep your settings
- The five `keel-memory` tools run in plan mode without waiting for you. An `ask` or `deny` rule of yours still wins.
- An upgrade no longer brings back entries you removed or moved in `settings.json` and `.mcp.json`; the preview lists them.
- `BACKLOG.md` becomes one backlog entry per heading, and the README of the backlog folder is not an item.
- Backup folders in `.claude/` (`backups/`, `*.bak`) are no longer listed in `DOCS.md`.
- A session that is open while an older project is upgraded is no longer blocked by the moved hooks.
- Searching no longer changes a history database from before keel-memory 1.3.

## 0.14.0: a backlog in the project history
- Work for later is saved with the history (database or files) as kind `backlog`, with a priority. Ask "what is left?", or see it at the start of a session and on `/view-history`.
- A finished item becomes a memory: same entry, the result on top, the original request below.
- An existing `.claude/backlog/` is searched too, and imported when the history is a database.

## 0.13.1: one command for updates, a new history page
- `/keel:update` checks keel, graphify, gitleaks and imported skills, shows what changed and updates what you pick. graphify is tried on a sample after the update and goes back by itself if the code map stops working.
- A notice at the start of a session when keel is behind, or when a project was set up with another version. At most once a day; choose it in the hooks question.
- `/view-history` is redesigned: overview with activity and open to-dos, outline, details, code blocks with colours, and a Documents tab for the project's own Markdown files.
- graphify 0.9.138 is the tested version, and the code map is rebuilt when the graphify version changes.
- The secret scan catches much more: `git add . && git commit` in one command, secrets removed again before the push, other branches, tags and remotes, Django's `SECRET_KEY`, more kinds of keys, files sent through an MCP server, and values copied out of your `.env`. False alarms can be allowed one by one.
- The git hooks question now also installs `pre-push`; `/keel:setup-status` warns about `.env` files that git tracks or does not ignore.
- Bundled skills refreshed: `domain-modeling`, `improve-codebase-architecture`, `systematic-debugging`.

## 0.13.0: one folder for keel, better history search
- keel's own files live in `.claude/keel/` only; `/keel:setup` moves an older project there.
- Third-party skills are copied only when you pick them, and removed when you take them out.
- History search takes whole questions, code names, whole ticket ids and close spellings; entries are saved with keywords.

## 0.12.0: permissions and git strategy per repository
- `docker exec` is left to you, and one repository can follow its own branching strategy.
