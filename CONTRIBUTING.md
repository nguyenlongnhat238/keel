# Contributing to keel

Bug reports, ideas and pull requests are welcome, in English or Vietnamese. For a larger change, open an issue or a [discussion](https://github.com/nguyenlongnhat238/keel/discussions) first, so that nobody works for nothing. Report security problems [privately](SECURITY.md).

## Start

You need Python 3.8 or later and git. Nothing has to be installed.

```bash
git clone https://github.com/nguyenlongnhat238/keel && cd keel
python3 tools/test.py                      # all tests, in parallel, about a minute
python3 tools/test.py secret update        # only tests with these words in their name
claude --plugin-dir plugins/keel           # try your version in any project
claude plugin validate plugins/keel
```

The tests run on Linux, macOS and Windows for every pull request.

## How it is built

The skills (`plugins/keel/skills/`) talk to the user. A helper without dependencies, `plugins/keel/scripts/setupctl.py`, does everything that must be exact and testable: scanning, choosing questions, keeping state per phase, rendering templates, JSON and block merges, 3-way merges, backups, reset and restore, validation. Every command prints JSON.

```
plugins/keel/
├── skills/            setup, setup-status, setup-reset, update, and a drafting guide per phase
├── scripts/           setupctl.py and the keel/ package: scan → questions → context → generate → planning (with merge) → applying;
│                      undo and health for reset, restore and checks
├── questions/         bank.json: every question in English and Vietnamese, with conditions and defaults
├── templates/         what is written into projects: core/{en,vi}, agents, hooks, memdb, stacks/*.json, manifest.json
└── CHANGELOG.md       what /keel:update and the notice show
tests/                 setup, hooks, platforms, stacks, releases
tools/                 test.py, release.py, vendor.py
evals/                 does keel help? The same tasks with and without it
```

## Rules

- **Standard library only**, Python 3.8 or later, and nothing that works only on one system. Always name the encoding when you open a file.
- **A test first.** For a bug, write the test that fails, then fix it.
- **Ask an existing project nothing twice.** A new question gets a new `id` and `"since": "<next version>"`.
- **Write both languages** when you change a question or a template in `core/`.
- **No real secrets in tests, and no text that looks like one.** Put it together in code (`"AKIA" + "X" * 16`), or GitHub and the scan will stop the push.
- **Be honest about the guards.** They lower a risk and are not a sandbox. Say what a change still lets through.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/): `fix(hooks): …`, `feat(setup): …`.

## Add a stack

A stack is one JSON file in `plugins/keel/templates/stacks/`. No code is needed.

1. Copy the file that is closest: `go.json` for a compiled language, `nextjs.json` for a web framework, `django.json` for a backend framework. Name it after the new `id`.
2. Fill it in. The test below explains every mistake in plain words.
   - `detect`: `files_any` are files of which one must exist. `package_deps_any` are names in `package.json`. `file_contains_any` are words in a file, for frameworks that share it, such as Rails in a `Gemfile`.
   - `priority`: the highest match wins. 10 for a plain language, 60 to 90 for a framework. Nuxt must beat Vue.
   - `commands`: `install` and `test` at least; also `dev`, `build`, `lint`, `format`. `{{pm}}` becomes the package manager that was found.
   - `permissions`: under `allow` only commands that read, test, lint or build. What installs, publishes or changes a database belongs under `ask`.
   - `convention_hints`: what Claude should look up in such a project before it writes the conventions.
   - `scaffold`: the official command that creates a new project, and the choices keel offers.
3. Run `python3 tools/test.py stack`.
4. Try it: `claude --plugin-dir plugins/keel` in a real project with this stack, then `/keel:setup`. Say in the pull request what you saw.

Optional but valuable: `templates/expertise/<id>.md`, the mistakes that hurt in production with this framework. With it, projects can also choose a `<id>-engineer` agent.

## Releases (maintainers)

```bash
python3 tools/vendor.py check              # do the bundled skills have a newer upstream?
python3 tools/release.py version 0.18.0    # writes the number where it belongs
# write the section "## 0.18.0: headline" at the top of plugins/keel/CHANGELOG.md, commit, then:
python3 tools/release.py check             # versions, tests, validation, secrets, clean tree
git push origin main && git tag v0.18.0 && git push origin v0.18.0
```

The tag runs all checks again on three systems, publishes that section as the GitHub release and moves the branch `stable`, which the plugin directory and the update notice follow. After a change to the graphify version in `codemap.py`, compare the answers of the old and the new one on a real repository.
