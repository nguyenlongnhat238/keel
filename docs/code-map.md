[← keel](../README.md)

# Code map

An optional index of which function calls which, across every repository of the project.

## Which function calls which

Off unless you choose it. keel uses [graphify](https://github.com/Graphify-Labs/graphify) (Apache-2.0) to parse the code into a graph, and answers from it across every repository:

```
python3 .claude/keel/codemap/codemap.py callers NAME [--depth N]   # also: callees NAME, def NAME, outline FILE, build, status
```

- A static graph misses calls it cannot resolve, such as Celery's `task.delay()`, decorators and names in strings. `callers` therefore always adds a text search and lists what only that search found separately.
- It works on code only: no AI calls, no API key, nothing sent. Graphs live compressed in `.claude/.cache/codemap/`, never inside a repo, and refresh on the first lookup after the code changes.
- `explorer`, `code-analyst`, `impact-analyst` and `debugger` use it instead of grepping a name. It saves tokens when it means fewer files are read; against a single grep the difference is small, so it suits larger or multi-repo projects.
- Each person needs `graphify` (`uv tool install graphifyy==0.9.138`, about 200 MB); setup asks before installing it. Without it, lookups fall back to the text search. keel does not run `graphify install`, which edits `CLAUDE.md` and adds its own hooks.
