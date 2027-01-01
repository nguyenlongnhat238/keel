[← keel](../README.md)

# Work history and backlog

How memories, plans, the worklog and the backlog are stored, searched and browsed.

## Searchable work history, stored the way you choose

Setup prints a comparison table, then asks how memories, plans, the worklog and the backlog are kept:

| | Files + SQLite index (default) | SQLite database | Files only |
|---|---|---|---|
| Stored in | `.claude/memories/`, `plans/`, `backlog/`, `WORKLOG.md` | `.claude/data/history.db` (gitignored) | `.claude/memories/`, `plans/`, `backlog/`, `WORKLOG.md` |
| Claude writes with | MCP `memory_save` / `memory_update` (creates the `.md` file) | MCP `memory_save` / `memory_update` | markdown files (Claude Code asks each time) |
| Claude searches with | MCP `memory_search` (ranked, keyword/ticket/date) | MCP `memory_search` | Grep |
| You browse with | the files, or `/view-history` | `/view-history` | the files |
| Strength | Reviewable in MRs, `git diff`, shared through git, cheap to search | Tidy `.claude/`, no file clutter, structured | Nothing extra that can break |
| Limit | File count grows | Local only: the team sees it only via `export`; no hand edits; back the file up | Slower and costlier as history grows |

Search goes through the bundled `keel-memory` MCP server (stdio, stdlib only, no network), using a SQLite FTS5 index in `.claude/.cache/` that refreshes itself on every query. Accents are optional, so `thoi gian` finds `thời gian` and `diem` finds `điểm`. Secrets are redacted before anything is indexed or saved. Architecture decisions (`decisions/`) are always files. CLI: `python3 .claude/keel/memdb/keel_memdb.py search <words> [--ticket X] [--since YYYY-MM-DD]`, plus `save` and `update` (both take `--keywords "a, b"`). Database mode adds `export` (markdown into `.claude/export/<timestamp>/`). When you switch to database mode, the existing files are imported (see the tidy rules above).

### Finding things again

A whole question works as well as keywords. An entry ranks higher the more of the words it has, and each hit says which words it lacks. `QuizTimer` finds "quiz timer", `uploads` finds "upload", a misspelled word falls back to the closest one in the history (and says so), and a ticket is matched whole: `LMS-4` is not `LMS-41`, and `#123` / `!45` work too. Search matches words, not meaning, so each entry Claude saves carries a `Keywords:` line with synonyms, the terms in the other languages you use, error texts and file names. Entries written before 0.13 have no such line until someone adds it (`memory_update` with `keywords`, or by hand in the file). When a new entry is about the same topic as an earlier one, the save result names that one.

### Backlog

Work for later is kept in the same place, as entries of kind `backlog` with a priority. Say "add this to the backlog" or "what is left to do?"; the most urgent items are also named when a session starts. When an item is finished (or dropped), `memory_update` with `done=true` turns that same entry into a memory: the result on top, the original request below, dated the day it was finished. Search marks open items "not done yet", and saving a memory or plan about the same ticket or topic points at the item so that it gets closed. An existing `.claude/backlog/` or `.claude/BACKLOG.md` is picked up as it is: files with `Status: done` count as memories, each other file is one item, and database mode imports them. In database mode the backlog stays on your machine; choose files if the team should share it through git. CLI: `save --kind backlog`, `search --kind backlog`, `update <id> --done`.

### It works by itself, without questions

The server and all its tools are approved in the project's `.claude/settings.json`, its tools are always loaded, and a prompt about something the project has dealt with before gets the matching history entries attached automatically (at most three titles, each once per session). One condition is outside keel's control: Claude Code ignores a project's allow rules until you trust that folder. Run `claude` in it once and choose "Yes, I trust this folder"; trusting a parent folder does not count. Setup and `/keel:setup-status` tell you when this is missing. To turn the automatic lookup off, set `"history_recall": {"enabled": false}` in `.claude/keel/hooks/keel-hooks.json`.

The history tools never wait for you: the server is pre-approved in the project's `.claude/settings.json`, its five tools are allowed, and a hook (`memory_allow.py`) approves exactly these five in plan mode too, saving included. They work as soon as you trust the folder. To be asked anyway, put a tool under `permissions.ask`, e.g. `mcp__keel-memory__memory_save`.

## Browse the history yourself with `/view-history`

It opens a local page over the database (or the files):

- *Overview*: entries per day over the last 12 months, the backlog by priority, open to-dos collected from plans and memories, and the tickets worked on last.
- *Reading*: an outline, details and keywords beside the text, code blocks with colours and a copy button, tables, callouts, to-do progress, links to entries of the same ticket and to entries that mention the same files.
- *Finding*: type, ticket and date filters, accent-insensitive search with highlights, `"exact phrase"` and `-exclude`, sorting, keyboard keys (press `?`), and download of the filtered result.
- *Documents tab*: the project's own Markdown, read-only: `CLAUDE.md`, what is in `.claude/` (rules, agents, skills, notes) and the `.md` files of each repository. Files git ignores, links to files outside the project and dependency folders are left out; secrets are masked; a file over 300 KB shows its beginning, and at most 800 files are listed.

New entries appear while it is open. The page listens on `127.0.0.1` behind a random address, loads nothing from the internet and stops 15 minutes after you close it. `python3 .claude/keel/memdb/keel_memdb.py ui --static history.html` writes the history, without the Documents tab, as one file with the data inside.
