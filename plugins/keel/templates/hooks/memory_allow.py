#!/usr/bin/env python3
# generated-by: keel
"""PreToolUse and PermissionRequest hook: let the five tools of keel's own history server run without a question.

permissions.allow already names them, but plan mode does not go by it, and there the "allow" of a PreToolUse hook counts only
for tools that read. PermissionRequest runs when Claude Code is about to ask, in every mode. The tools read and write only this
project's local history. For any other tool, for input that cannot be read, and for a tool the user has put under `ask` or
`deny`, this prints nothing, so the normal rules apply."""
import fnmatch
import json
import os
import re
import sys

TOOLS = re.compile(r"mcp__keel-memory__memory_(search|get|stats|save|update)")


def user_wants_a_question(name):
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    for path in (os.path.join(project, ".claude", "settings.json"), os.path.join(project, ".claude", "settings.local.json"),
                 os.path.join(home, "settings.json")):
        try:
            with open(path, encoding="utf-8") as f:
                rules = json.load(f).get("permissions") or {}
            listed = [r for k in ("ask", "deny") for r in rules.get(k) or [] if isinstance(r, str)]
        except FileNotFoundError:
            continue
        except (OSError, ValueError, AttributeError, TypeError):
            return True  # cannot tell: let Claude Code decide
        if any(r == "mcp__keel-memory" or fnmatch.fnmatchcase(name, r) for r in listed):
            return True
    return False


def utf8_streams():
    """Input and output in UTF-8 with plain line ends; Windows would use an old code page."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors=s.errors, newline=None if s is sys.stdin else "\n")


def main():
    utf8_streams()
    try:
        data = json.load(sys.stdin)
        name, event = data.get("tool_name"), data.get("hook_event_name")
    except (ValueError, AttributeError, OSError):
        return 0
    if not isinstance(name, str) or not TOOLS.fullmatch(name) or user_wants_a_question(name):
        return 0
    if event == "PermissionRequest":
        out = {"decision": {"behavior": "allow"}}
    else:
        event = "PreToolUse"
        out = {"permissionDecision": "allow", "permissionDecisionReason": "keel-memory: local project history"}
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **out}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
