[← keel](../README.md)

# Security

What the hooks and permissions protect, how to tune them, and what still gets past them.

## Security enforced by hooks, not just words

A hook blocks the usual ways of reading `.env` values, including wildcards and recursive searches; key names stay available via `.claude/keel/hooks/env-keys.sh`. This lowers the risk but is not a sandbox: scripts, shell variables or encoded commands can still get past it. `sudo`, push and MR/PR always ask.

## Credentials in `.claude/settings.local.json`, as text or JSON

Claude never sees the values, but can use them in commands:

```json
{"env": {"GITLAB_TOKEN": "…", "IDP_TESTING": {"username": "…", "password": "…", "host": "…", "folder": "…"}}}
```

- *Text* works as Claude Code does it: `$GITLAB_TOKEN`. *JSON*: every field becomes a variable, such as `$IDP_TESTING_HOST` and `$IDP_TESTING_PASSWORD`; `$IDP_TESTING` is the whole object, for `jq`. Claude Code alone would pass the text `[object Object]`.
- `.claude/keel/hooks/env-keys.sh .claude/settings.local.json` lists the names and which values are empty.
- A secret in the output of a command is replaced by its name, as in `[hidden: $IDP_TESTING_PASSWORD]`. Secrets are recognised by their name (password, token, secret, key…) or as a long random text; a host or a user name stays readable. Not covered: a command that fails, and a value that is encoded or shorter than 6 characters.
- Start a new session after adding the first JSON value; later edits work at once. The variables exist in Bash commands only, not in `.mcp.json` or in PowerShell.

## Secrets and `.env` files stay out of the repository

Before Claude runs `git commit` or `git push`, or sends files through an MCP server, a hook looks at what would go in:

- *What it looks for*: env files and other files that hold secrets (`*.p12`, `.netrc`, `*.tfstate`…), known kinds of keys (AWS, GitHub, GitLab, Slack, Stripe, OpenAI, Anthropic, Google, npm…), passwords in code, URLs and headers, and **the values of your own `.env` files and of `env` in `settings.local.json`**, under any name and in base64. Those are compared on your machine and never printed; a finding names only the key. If [gitleaks](https://github.com/gitleaks/gitleaks) is installed, its rules are added.
- *What it looks at*: `git add . && git commit` is played through on a copy of the index first, so the check sees what the commit will contain. A push is checked commit by commit, for every branch and tag it sends and for that remote: a secret that was added and removed again is still in the history.
- *For people too*: answer Yes to the git hooks question and the same check runs as `pre-commit` and `pre-push` in each repository, for your terminal, IDE and scripts. This is the stronger net, so it is worth having.
- *False alarm?* Each finding has an id. Add it to `"secret_scan": {"allow": ["<id>"]}` in `.claude/keel/hooks/keel-hooks.json`, or leave files out of the content check with `"allow_paths": ["tests/fixtures/*"]`. `"compare_env": false` stops the comparison with your `.env` files.
- *What still gets past it*: without the git hooks, a script or `make release` that commits by itself; `git commit --no-verify`; a secret that is encrypted, split up or an ordinary word; pictures and archives. Turn on push protection or secret detection on GitHub or GitLab as well, and replace any secret that was ever pushed.

## Optional "no AI footprint" mode

It turns off attribution, adds a rule against mentioning AI anywhere in the repo, and hides `.claude/` via `.git/info/exclude` instead of `.gitignore`.
