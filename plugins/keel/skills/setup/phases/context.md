# Phase guide: context

**Trust order for every draft in this setup:**
1. The source's own documents.
2. The previous setup (legacy phase).
3. What you infer from code.

When they disagree, show the disagreement and ask; never silently pick one.

## Source documents (D1, D2) — before asking the first batch
1. Run `docs`. It lists the project's own documentation, most important first: docs folders, READMEs, architecture/design notes, ADRs, specs, OpenAPI files, office files and PDFs. `sensitive` marks names that look like contracts, invoices, quotations or personal data.
2. If D1 is in the batch, read before asking. Budget: the ~15 most important files, or ~60k characters in total.
   - Markdown/text/OpenAPI/PDF: use the Read tool.
   - `.docx`/`.pptx`/`.xlsx`: use `doc-text <path>`.

   Skim the long ones: headings, scope, requirements, flows, roles, business rules, integrations, environments, glossary.
3. **Sensitive documents** (e.g. a contract): take only what matters for engineering, such as scope, deliverables, milestones, acceptance criteria, constraints, SLAs and technical requirements. Never copy personal data, IDs, bank details, prices or salaries into `.claude/` unless the user explicitly asks.
4. Print in chat, before the batch:
   - a 5–10 line synthesis;
   - which documents you read;
   - contradictions with the code, e.g. "the spec says roles A/B/C; the code has only A/B".
5. D1 = **Read & synthesise** → send `texts["docs.digest"]`: Markdown, ≤80 lines, written for an engineer joining tomorrow. It goes into `.claude/DOCS.md`, together with a catalogue of every document.
   - Sections: Overview & scope · Users/roles · Key business rules & flows · Integrations & environments · Non-functional requirements/constraints · Open questions / contradictions.
   - Cite the source file after each point, e.g. `(docs/spec.docx)`.

   D1 = **Index only** → send a short `texts["docs.digest"]`: one line per important document, saying when to read it.
6. Use the docs as the **primary source** for the Q4 summary draft, the Q7 glossary (terms the docs define) and the Q5 links (URLs found in docs). Later, also for architecture, conventions and docker.
7. **D2** appears only for a docs folder outside every repository. "Move" puts the originals into `.claude/docs/source/` (recommended: nothing is lost, root gets tidy). "Delete" removes them after a backup. Both run only after the files are written, as a post action you confirm again; the catalogue in DOCS.md already points to the new location.

## Q4 (project description)
- If the project has code or docs, draft a 5–10 line summary: first from the source documents above, then from root and repo READMEs, `package.json`/`pyproject.toml` descriptions, top-level folders, docker-compose services. State only what the files support; mark guesses as questions ("Client: ?").
- Print the draft in chat, then ask the batch. If the user picks the draft, send it as `texts["context.summary"]`, applying their notes.
- If they pick "answer a few questions", ask in one message: what the project is, who the client is, main goals, current stage (e.g. discovery / MVP / production / maintenance). Compose 5–10 lines and send it.

**Q5 (links)**: if they paste links (via Other or in chat), store them as a Markdown list `- [Short description](url)` in `texts["context.links"]`. Never fetch private links.

**Q7 (glossary)**: Markdown table `| Term | Meaning |` plus a "Stakeholders" list (`- Role: name/contact`), in `texts["context.glossary"]`.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.

## Integrating the user's own .claude documents
`docs` lists documents the user keeps inside `.claude/` (`origin: "claude"`, e.g. `.claude/CONTEXT.md`, `.claude/NOTES.md`, `.claude/docs/*`). They must not live on next to the new structure: with D1 = synthesise, their content moves into keel's files and the old files go away after `apply` (backed up).
1. Read **all** of each one, not a skim: nobody will look at the original again. Sort every fact by destination:
   - project, client, links, glossary, stakeholders → the context texts (`CONTEXT.md`);
   - components, data flow, infrastructure → `arch.body` (`ARCHITECTURE.md`; choose "draft" in Q12);
   - code style and patterns → conventions; container commands → `docker.commands`; gotchas and history → `legacy.notes`;
   - business rules, requirements, everything else worth keeping → `docs.digest` (`DOCS.md`).
2. Check facts against the code. Drop what is outdated, and list what you dropped in the review.
3. Before `plan`, send the map as `texts["tidy.docs"]` (`answer --phase context`), one line per document:
   ```
   .claude/CONTEXT.md -> .claude/CONTEXT.md
   .claude/notes/deploy.md -> .claude/DOCKER.md, .claude/DOCS.md
   .claude/docs/api-spec.pdf -> .claude/docs/source
   ```
   The target must be a file this setup writes. Use `.claude/docs/source` for long references and binaries (specs, PDFs, office files) that a summary would impoverish: they are moved unchanged and catalogued in `DOCS.md`.
4. A document you did not integrate must not be in the map: it stays and is reported as `not_integrated`.
