#!/bin/sh
# Start a hook of keel with the Python of this machine. Usage: run.sh <script.py> [arguments]
# settings.json is shared by a team: Linux and macOS have `python3`, Windows mostly `python` or `py`, and there
# `python3` can be a link to the Microsoft Store that only prints a message.
for py in python3 python; do
  at=$(command -v "$py" 2>/dev/null) || continue
  case "${OS:-}:$at" in
    Windows_NT:*) "$py" -c "" >/dev/null 2>&1 || continue ;;
  esac
  exec "$py" "$@"
done
if command -v py >/dev/null 2>&1; then
  exec py -3 "$@"
fi
echo "keel: Python 3.8 or newer was not found, so this hook of .claude/settings.json did not run: $1" >&2
exit 1
