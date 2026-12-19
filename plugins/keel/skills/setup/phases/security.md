# Phase guide: security

Ask Q24 (AI presence) first. When the root is a git repo, Q23 (push .claude) follows and its recommendation depends on Q24.

## Before Q25 (permission bundles)
Print what each bundle contains, using the detected stacks from the `scan` and `${CLAUDE_PLUGIN_ROOT}/templates/stacks/<stack>.json`:
- **Allow: safe reads**: `git status/diff/log/show/branch/rev-parse/fetch`, `ls`, `pwd`, and the env-keys helper.
- **Allow: build/test/lint**: the stack's `permissions.allow` entries. Fill in `{{pm}}` with the package manager.
- **Ask: git writes**: `git merge/rebase/reset --hard/branch -D/tag`, MR/PR merge.
- **Ask: deps/docker**: the stack's `permissions.ask` entries, `rm -rf`, and the state-changing `docker compose` commands.

Also state which rules apply whatever the bundles are:
- **Always ask**: `git push`, PR/MR creation, `sudo`, `env`/`printenv`.
- **Commit**: `git commit` is ask, or allow when autocommit = yes in the git phase.
- **Always deny**: reading `.env*` secrets and `.claude/settings.local.json`.

Extra rules typed via Other must use the format `allow|ask|deny <rule>`, one per line (e.g. `allow Bash(make test *)`).

## Q25b (env files)
Only list env file **names**. Never open them.

## Q26 (sudo)
Explain the options in one or two lines each before asking. Storing a sudo password in plain text is not offered. If the user insists via Other, warn about the risk, recommend `user_runs` or a scoped sudoers entry, and record their decision.

## Q34 (git pre-commit)
The hook is copied only into repos that have no `pre-commit` hook yet. Existing hooks are never overwritten.
