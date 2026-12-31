#!/bin/sh
# List key NAMES (never values) of env files, and of `env` in a settings .json. Usage: env-keys.sh <file> [file...]
if [ "$#" -eq 0 ]; then
  echo "usage: env-keys.sh <file> [file...]" >&2
  exit 2
fi
missing=0
for f in "$@"; do
  if [ ! -f "$f" ]; then
    echo "env-keys: file not found: $f" >&2
    missing=1
    continue
  fi
  case "$f" in
    *.json)
      py=$(command -v python3 || command -v python) || { echo "env-keys: python is needed for $f" >&2; missing=1; continue; }
      "$py" "$(dirname "$0")/settings_env.py" keys "$f" || missing=1
      continue ;;
  esac
  printf '# %s\n' "$f"
  sed -n 's/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}\([A-Za-z_][A-Za-z0-9_.-]*\)[[:space:]]*=.*/\2/p' "$f"
done
exit "$missing"
