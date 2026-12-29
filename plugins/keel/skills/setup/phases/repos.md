# Phase guide: repos

## Existing repositories
- **Stack**: the scan looks at the repo root, then one folder below it (`code_dir`); commands of such a repo start with `cd <folder> &&`. **Q8s** is asked only when source code is there but no stack was recognised, or when sub-folders hold different stacks (`stack_candidates`): do not recommend one, let the user choose the part Claude will work on most. When the user says a detected stack is wrong, or the code is deeper, send it at any time: `@@ text repos.<id>.stack` (a stack id or name such as `django`, or `none`) and, if needed, `@@ text repos.<id>.code_dir` (a folder inside the repo, e.g. `src/core`). These win over the scan everywhere. A name keel has no profile for is only shown in the documents.
- **Q8 (role per repo)**: the options are already ordered by the detected stack. Ask all repos in one call when there are ≤4.
- **Q8r (relations)**, only with 2+ repos: before asking, draft 2–6 lines on how the repos relate, from evidence such as API base URLs in env templates or config, shared packages, docker-compose `depends_on`, and proxy configs. Print the draft, then ask. Send the result as `@@ text repos.relations`.
- **Q9 (conventions)**: if the answer is "analyse":
  1. For every repo, launch an `Explore`/`explorer` subagent in parallel. Give it the repo path and the `convention_hints` from `${CLAUDE_PLUGIN_ROOT}/templates/stacks/<stack>.json`. Ask it to report, with file:line evidence:
     - folder structure
     - naming (files, classes, functions, variables)
     - main patterns (DI, layering, state management)
     - error handling and validation
     - tests (framework, location, naming)
     - lint/format config and key rules
     - import style
     - anything unusual
  2. Turn each report into a convention document of 25–60 lines, written in the `.claude` language. Use the sections `## Structure`, `## Naming`, `## Patterns`, `## Errors & validation`, `## Tests`, `## Lint & format`, `## Do / Don't`. Write rules, not observations ("Put new modules under `src/modules/<name>/`").
  3. Show the documents, at most 2 per message, and ask per repo with AskUserQuestion. Use header = repo name and the options "Use" (Recommended) and "Adjust" (the user adds notes). Then send `@@ text repos.<id>.conventions`.
- **Q11 (commands)**: if the user typed custom commands, they arrive as free text such as `build=...; test=...`, which the helper parses. Keys that are not mentioned keep the detected command; an empty value (`test=`) says the repo has no such command. npm's placeholder script ("no test specified") is not reported as a test command: say the repo has no tests instead of suggesting `npm test`.

## No source code yet (Q10: no repo, or only empty repos)
- **"Enter conventions"**: ask in chat for a shared convention or one per planned repo, then send `@@ text conventions.common`.
- **"Plan & set up source"**: the helper asks layout and parts, then per part: language (backend only; Other accepts .NET, PHP…), framework, folder name, package manager, runtime version, framework version, structure, test, lint, ORM, database (backend), API style, auth (backend), extra libraries (multi-select; Other = more package names, comma-separated), then Docker once. Before the libraries question, print one line per suggested library (name: what it is for). If the user picks Other for a framework, say no generator exists for it and that part must be scaffolded by hand.
- Supported generators: Django, FastAPI, Flask, NestJS, Express, Next.js, React (Vite), Vue (Vite), plus Spring Boot, .NET, Go, Laravel, Flutter and generic Node/Python (fewer options).
- After the scaffold questions, follow section 3 of the main skill (`scaffold-plan` → confirm → run → starter code → commit → `scan`). Then ask the convention questions for the new repos.
- **Conventions for a freshly scaffolded repo** (Q9 = analyse): start from `scaffold-plan.starter` (structure, libraries, tools) and the starter code that was just written. Write rules that keep new code consistent with that skeleton: where each kind of file goes (with the real folder names), naming, how config/env, errors, validation, DB access and auth are done, test placement and naming, and the lint/format commands. Cite the starter files as examples ("follow `app/api/routers/health.py`").
- **"Later"**: the phase becomes `deferred`, and the next `/keel:setup` → Continue asks again.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
