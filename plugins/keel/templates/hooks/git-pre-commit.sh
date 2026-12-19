#!/bin/sh
# Git pre-commit hook: reuse the project's secret scanner for human commits too.
# Installed by /keel:setup (copied to <repo>/.git/hooks/pre-commit).
repo=$(git rev-parse --show-toplevel) || exit 1
dir=$repo
project=""
while [ "$dir" != "/" ]; do
  if [ -f "$dir/.claude/hooks/secret_scan.py" ]; then project=$dir; break; fi
  dir=$(dirname "$dir")
done
if [ -z "$project" ]; then
  echo "pre-commit: .claude/hooks/secret_scan.py not found; skipping secret scan" >&2
  exit 0
fi
py=python3
command -v python3 >/dev/null 2>&1 || py=python
esc=$(printf '%s' "$repo" | sed 's/\\/\\\\/g; s/"/\\"/g')
printf '{"tool_name":"Bash","tool_input":{"command":"git commit"},"cwd":"%s","session_id":"git-pre-commit"}' "$esc" \
  | CLAUDE_PROJECT_DIR="$project" "$py" "$project/.claude/hooks/secret_scan.py"
status=$?
if [ "$status" -ne 0 ]; then
  echo "pre-commit: commit blocked by secret scan (see above)." >&2
  exit 1
fi
exit 0
