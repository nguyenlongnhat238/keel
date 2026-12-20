# Phase guide: repos

## Existing repositories
- **Q8 (role per repo)**: the options are already ordered by the detected stack. Ask all repos in one call when there are ≤4.
- **Q8r (relations)**, only with 2+ repos: before asking, draft 2–6 lines on how the repos relate, from evidence such as API base URLs in env templates or config, shared packages, docker-compose `depends_on`, and proxy configs. Print the draft, then ask. Send the result as `texts["repos.relations"]`.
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
  3. Show the documents, at most 2 per message, and ask per repo with AskUserQuestion. Use header = repo name and the options "Use" (Recommended) and "Adjust" (the user adds notes). Then send `texts["repos.<id>.conventions"]`.
- **Q11 (commands)**: if the user typed custom commands, they arrive as free text such as `build=...; test=...`, which the helper parses.

## No repository (Q10)
- **"Enter conventions"**: ask in chat for a shared convention or one per planned repo, then send `texts["conventions.common"]`.
- **"Scaffold"**: the helper asks layout, parts, and then per part: stack, name, package manager, structure, test, lint, ORM, API, auth. If the user picks Other for a stack, note that no generator exists for it and the scaffold for that part must be manual.
- After the scaffold questions, follow section 3 of the main skill (`scaffold-plan` → confirm → run → `scan`). Then ask the convention questions for the new repos.
- **"Later"**: the phase becomes `deferred`, and the next `/keel:setup` → Continue asks again.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
