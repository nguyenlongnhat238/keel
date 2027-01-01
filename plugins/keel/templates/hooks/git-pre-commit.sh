#!/bin/sh
# Git hook: reuse the project's secret scanner for what people, IDEs and scripts do too.
# Installed by /keel:setup (copied to <repo>/.git/hooks/pre-commit and <repo>/.git/hooks/pre-push).
hook=$(basename "$0")
repo=$(git rev-parse --show-toplevel) || exit 1
dir=$repo
project=""
last=""
while [ "$dir" != "$last" ]; do # a path ends at / or, on Windows, at C:
  for d in .claude/keel/hooks .claude/hooks; do # the second one: projects set up before keel 0.13
    if [ -f "$dir/$d/secret_scan.py" ]; then project=$dir; scan=$dir/$d/secret_scan.py; break 2; fi
  done
  last=$dir
  case "$dir" in */*) dir=$(dirname "$dir") ;; esac
done
if [ -z "$project" ]; then
  echo "$hook: .claude/keel/hooks/secret_scan.py not found; skipping secret scan" >&2
  exit 0
fi
export CLAUDE_PROJECT_DIR="$project"
run() { # with the Python that run.sh finds
  if [ -f "$(dirname "$scan")/run.sh" ]; then sh "$(dirname "$scan")/run.sh" "$@"; else python3 "$@"; fi
}
if [ "$hook" = pre-push ]; then
  run "$scan" --pre-push "$1" "$2" # git writes the refs to stdin
  status=$?
else
  esc=$(printf '%s' "$repo" | sed 's/\\/\\\\/g; s/"/\\"/g')
  printf '{"tool_name":"Bash","tool_input":{"command":"git commit"},"cwd":"%s","session_id":"git-pre-commit"}' "$esc" \
    | run "$scan"
  status=$?
fi
if [ "$status" -ne 0 ]; then
  echo "$hook: blocked by secret scan (see above)." >&2
  exit 1
fi
exit 0
