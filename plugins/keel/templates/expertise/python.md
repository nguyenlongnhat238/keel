### How it is done well
- Type hints on every public function, checked by the repo's checker. `dataclass` or Pydantic for structured data instead of loose dicts; `Protocol` for seams that tests replace.
- `pathlib`, context managers for every resource, `logging` with lazy arguments (no `print` in library code), and specific exceptions raised with `from err`.
- Dependencies and tool configuration live in `pyproject.toml`; use the repo's environment tool (uv, poetry, pip), never a global install.
- Entry points in `if __name__ == "__main__"` or `[project.scripts]`; importing a module must have no side effects.
### Traps that reach production
- Mutable default arguments and closures that capture a loop variable.
- `except Exception: pass` hides bugs; a bare `except` also catches `KeyboardInterrupt`.
- Naive datetimes: use aware UTC (`datetime.now(timezone.utc)`), and convert at the edges.
- `float` for money: use `Decimal` created from strings.
- `requests` without `timeout` waits forever.
- `pickle`, `yaml.load`, `eval` and `subprocess(..., shell=True)` with outside data are code execution.
- Threads do not speed up CPU work under the GIL; a sync call inside `async` blocks the loop; keep a reference to tasks from `asyncio.create_task`, or they may be garbage-collected.
- `assert` disappears with `-O`: never use it for validation. Always pass `encoding="utf-8"` to `open`.
### Verify
- pytest with `tmp_path`, `monkeypatch` and `parametrize`. Patch where a name is used, not where it is defined. Run linter and type checker.
