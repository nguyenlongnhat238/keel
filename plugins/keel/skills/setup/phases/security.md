# Phase guide: security

Ask Q24 (AI presence) first. When the root is a git repo, Q23 (push .claude) follows and its recommendation depends on Q24.

## Before Q25 (permission bundles)
Print what each bundle contains, using the detected stacks from the `scan` and `${CLAUDE_PLUGIN_ROOT}/templates/stacks/<stack>.json`:
- **Allow: safe reads**: `git status/diff/log/show/branch/rev-parse/fetch`, `ls`, `pwd`, and the env-keys helper.
- **Allow: build/test/lint**: the stack's `permissions.allow` entries. Fill in `{{pm}}` with the package manager. When Docker is used, also `docker exec *` and `docker compose exec *`: any command inside a container runs without a question, including migrations and `docker exec <c> env`, which prints the container's variables. Say so. To keep a question for some of them, the user adds a rule under Other, e.g. `ask Bash(docker exec * migrate*)`; ask wins over allow.
- **Ask: git writes**: `git merge/rebase/reset --hard/branch -D/tag`, MR/PR merge.
- **Ask: deps/docker**: the stack's `permissions.ask` entries, `rm -rf`, and `docker compose up/down/run/config`, `docker rm`, `docker volume rm`, `docker system prune`.

Also state which rules apply whatever the bundles are:
- **Always ask**: `git push`, PR/MR creation, `sudo`, `env`/`printenv`.
- **Commit**: `git commit` is ask, or allow when autocommit = yes in the git phase.
- **Always deny**: reading `.env*` secrets and `.claude/settings.local.json`. Its `env` may hold JSON objects: each field becomes a variable for commands (`$IDP_TESTING_HOST`), and secrets are masked in their output.

Extra rules typed via Other must use the format `allow|ask|deny <rule>`, one per line (e.g. `allow Bash(make test *)`).

## Q25b (env files)
Only list env file **names**. Never open them.

## Q26 (sudo)
Explain the options in one or two lines each before asking. Storing a sudo password in plain text is not offered. If the user insists via Other, warn about the risk, recommend `user_runs` or a scoped sudoers entry, and record their decision.

## Q34 (git hooks)
One script is copied as `pre-commit` and as `pre-push`, each only into repos that do not have that hook yet. Existing hooks are never overwritten. It is the stronger net: it sees what really goes into a commit or a push, also from an IDE or a script, while the Claude Code hook has to work it out from the command. `git commit --no-verify` skips it. Each clone needs its own copy.
