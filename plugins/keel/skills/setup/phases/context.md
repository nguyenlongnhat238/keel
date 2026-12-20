# Phase guide: context

Before asking the batch that contains **Q4** (project description):
- If the project has code or docs, draft a 5–10 line summary from what is visible: root and repo READMEs, `package.json`/`pyproject.toml` descriptions, top-level folders, docker-compose services. State only what the files support; mark guesses as questions ("Client: ?").
- Print the draft in chat, then ask the batch. If the user picks the draft, send it as `texts["context.summary"]`, applying their notes.
- If they pick "answer a few questions", ask in one message: what the project is, who the client is, main goals, current stage (e.g. discovery / MVP / production / maintenance). Compose 5–10 lines and send it.

**Q5 (links)**: if they paste links (via Other or in chat), store them as a Markdown list `- [Short description](url)` in `texts["context.links"]`. Never fetch private links.

**Q7 (glossary)**: Markdown table `| Term | Meaning |` plus a "Stakeholders" list (`- Role: name/contact`), in `texts["context.glossary"]`.

**Previous setup:** if `legacy.mode` is not `none`, start every draft from the legacy comparison (see `legacy.md`), and correct it against the current code.
