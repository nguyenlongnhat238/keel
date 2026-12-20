# Phase guide: architecture

If Q12 = "draft from code":
1. Launch `explorer` subagents in parallel, one per repo. Ask each one for:
   - entry points and main modules
   - external dependencies (DB, cache, queues, third-party APIs)
   - the inbound and outbound API surface
   - config and environments
   - deployment hints (Dockerfile, CI)
   
   Use file:line evidence.
2. Write the body of `.claude/ARCHITECTURE.md` in the `.claude` language with these sections:
   - `## System overview`
   - `## Components` (one bullet per repo or service)
   - `## Data flow`, with at least one Mermaid `flowchart` and, if useful, a `sequenceDiagram` for the main use case
   - `## Repository relations`
   - `## Infrastructure & environments`
   - `## Open questions`
   
   Aim for 60–150 lines.
3. Show it and let the user approve or adjust it, then send `texts["arch.body"]`.

"skeleton" generates the sections with placeholders. No text is needed.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
