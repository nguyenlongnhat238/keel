# Phase guide: tickets

- **Q20**: the recommendation comes from the git remotes (GitLab/GitHub), with Jira as the fallback. Trello, Redmine and others arrive via Other.
- **Q20b (details)**: ask in one chat message for:
  - the project/board URL per platform;
  - the ticket key format (e.g. `PRJ-123`, `#123`);
  - the status flow (e.g. `To Do → In Progress → Review → Testing → Done`);
  - who moves tickets: the user or Claude, which always asks first.
  
  Send the answer as Markdown in `texts["tickets.details"]`.
- **Q21 (MCP)**: the helper writes the official remote MCP servers into `.mcp.json`, with OAuth and no token in the file:
  - Atlassian: `https://mcp.atlassian.com/v2/mcp`
  - GitLab: `https://<host>/api/v4/mcp`
  - Linear: `https://mcp.linear.app/mcp`
  - GitHub: `https://api.githubcopilot.com/mcp` with `Bearer ${GITHUB_PAT}`, read from the environment
  - Trello: `https://mcp.trello.com/v1`
  
  Mention that endpoints can change and that the user signs in with `/mcp`. If the user already has a claude.ai or user-level connector for the platform, recommend "already connected" to avoid duplicate tools.
