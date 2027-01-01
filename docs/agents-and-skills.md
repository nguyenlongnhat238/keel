[← keel](../README.md)

# Agents, tickets and skills

Which subagents and skills setup can create, and how the daily ticket flow uses them.

## Specialist, cost-aware subagents

haiku explores, opus plans once, sonnet does the specialist work, and the main session decides. Each detected stack gets its own engineer (`nestjs-engineer`, `django-engineer`, `nextjs-engineer`…). Its prompt combines a knowledge pack on that framework's production failure modes with this project's paths, commands, versions, libraries and conventions. The reviewer checks diffs against the same failure lists. The others are **opt-in**: setup asks about each one by area, recommends a few based on your project, and creates only those you pick:

| Stage | Agents |
|---|---|
| Analysis | `code-analyst`, `impact-analyst` |
| Spec | `spec-writer`, `business-analyst`, `plan-critic` |
| Development | `debugger`, `code-simplifier`, `upgrade-engineer`, `db-engineer`¹, `devops-engineer`¹ |
| Review | `failure-reviewer`, `performance-reviewer`, `contract-reviewer`¹, `ui-reviewer`¹, `security-auditor` |
| Test | `test-engineer`, `test-reviewer`, `acceptance-tester` |

¹ Offered only when the project has a database, Docker or CI, several repos or an API description, or a web or mobile app.

`/start-task` calls the chosen analysts and `spec-writer` when a ticket needs them, and `plan-critic` for risky plans. `/finish-task` adds only the chosen reviewers whose area the diff touches. Model and effort are adjustable per agent (`reviewer=opus/high`); by default `explorer` and `doc-writer` run at low effort, `planner` at high and the others at medium, whatever your session uses. Claude Code's built-in `Explore` and `Plan` agents would run on your session's model, so setup switches them off for the project and `explorer` and `planner` take over, in plan mode as well. While agents run, `/tasks` shows each one with its model and effort. Several roles were inspired by Anthropic's [official plugins](https://github.com/anthropics/claude-plugins-official) (`feature-dev`, `pr-review-toolkit`, `code-modernization`); the prompts are keel's own.

## Ticket-aware without commands

When a prompt mentions a ticket id or link (Jira, GitLab, GitHub, Linear), a `UserPromptSubmit` hook injects related history from `keel-memory`, plus a pointer to the start-task flow. This happens once per ticket per session. Ticket prefixes are learned from git history, so `UTF-8` is never taken for a ticket. `/start-task` explores read-only, plans in real **plan mode** (approval via `ExitPlanMode`) and creates the branch only after approval.

## Skills belong to the project, not to your user account

Every skill is copied into `.claude/skills/`, so each project has its own set and teammates get it with the repo:

- [obra/superpowers](https://github.com/obra/superpowers) (MIT): `verification-before-completion`, `requesting-code-review` (with the project's `reviewer` agent), `receiving-code-review`, `dispatching-parallel-agents`, plus `systematic-debugging` and `test-driven-development` when the Pocock *Debug & TDD* group is not chosen. Its planning and execution skills are left out because they keep their own plan files and commit on their own.
- `frontend-design` by Anthropic (Apache-2.0), offered when there is a web repo.
- `animate` by [Motion](https://github.com/motiondivision/ai-kit) (MIT), offered when there is a web part: when to use CSS or Motion, rules for React, Vue and plain JS, performance and reduced motion. It does not install the `motion` package. Motion's other skills need its MCP server or a paid account and are left out.
- Any other marketplace plugin you type: `skill-import` lists its skills, scripts and licence, then copies them after your confirmation.

Language servers, hooks and commands are not skills and only run as plugins. Those are installed at project scope, enabled for this project only.

## Curated skills from [mattpocock/skills](https://github.com/mattpocock/skills) (MIT)

These are skills, not agents. They are copied into `.claude/skills/` in groups you choose (none by default; take a group out later and its untouched copies are removed), and the upstream commit is pinned in `THIRD-PARTY-NOTICES.md`:

- *Debug & TDD*: `diagnosing-bugs`, `tdd`, `codebase-design` (which `tdd` refers to).
- *Design & domain*: `grilling` (say "grill me"), `domain-modeling`, `codebase-design`, `improve-codebase-architecture`. Their glossary and ADRs map to `.claude/GLOSSARY.md` and `.claude/decisions/`.
- *Handoff & research*: `handoff`, `research`, `prototype`, `writing-for-agents`.

Skipped on purpose:
- `code-review` clashes with the built-in `/code-review`.
- `grill-me` and `grill-with-docs` only start `grilling`.
- `to-spec`, `to-tickets`, `triage`, `wayfinder` and `implement-spec` need Matt's own tracker setup.
- `pr` and `git-guardrails` overlap with keel's git flow and hooks.
- Unfinished skills are left out.
