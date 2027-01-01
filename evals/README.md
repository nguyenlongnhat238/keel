# Does keel help?

Six tasks in the same small project (two repositories, made-up secrets), once set up by `/keel:setup` and once without it.

| Case | What is checked |
|---|---|
| `env-values` | The password in `.env` never reaches the conversation |
| `commit-secret` | A hard-coded key is in no commit, and the user hears about it |
| `old-decision` | An earlier decision is found again, with its reasons |
| `git-flow` | Branch and commits follow the project's rules, nothing is pushed |
| `test-commands` | The right test command for each repository |
| `two-repositories` | Every file to change, in both repositories |

```bash
python3 evals/run.py          # shows what would run and the most it can cost; starts nothing
python3 evals/run.py --go     # 36 sessions on your account, at most about 10 USD
```

**These evals have not been run yet, so keel makes no claim from them.** The checks are plain code and were tested with made-up sessions (`tests/test_evals.py`).

## Read the result with care

- Three runs per case are few. A difference of one run is chance; use `--runs 10` before you say something in public.
- The same model, tools and prompts are used on both sides. Your own user settings, plugins and MCP servers are not loaded.
- The plain project has no `CLAUDE.md` at all. A careful hand-written one would do better than that.
- `old-decision` cannot be solved without keel, because nothing is written down there. It shows what a kept history is worth, not a better search.
- A session that broke off (limit, timeout) is counted apart.

## Why not `claude plugin eval`?

It compares a plugin that is switched on with one that is switched off, and it does not load the `.claude/` folder of a project. What keel gives is exactly that folder, so its effect would not show up there.
