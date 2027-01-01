# Security

## Report a problem

Please use [Report a vulnerability](https://github.com/nguyenlongnhat238/keel/security/advisories/new) on GitHub, not a public issue. Say which version you use, what you did and what happened. Never include real secrets: a made-up value is enough. If GitHub does not offer you that form, open an issue that only asks for a private contact, without the details.

You get an answer within a week. Fixes go into the newest version; older ones get none.

## What counts

Yes:

- the env guard or the secret scan misses a **common** way to read `.env` values or to commit a secret;
- keel prints, stores or sends a value it should hide;
- keel writes outside the project folder, or changes files without the confirmation it promises;
- the history page or the `keel-memory` server can be reached by another site or machine;
- something in a repository (a file name, a commit message, a document) makes keel run a command.

Known limits, described in [docs/security.md](docs/security.md):

- The guards are not a sandbox. Scripts, shell variables, encoded commands and `git commit --no-verify` get past them.
- Claude Code itself decides whether hooks run: a project that is not trusted runs none.

An idea how to narrow a known limit is welcome as a normal issue.
