#!/usr/bin/env python3
"""`env` of .claude/settings.local.json, for values that are JSON objects.

  "IDP_TESTING": {"username": "…", "password": "…"}   ->   $IDP_TESTING_USERNAME, $IDP_TESTING_PASSWORD

Claude Code hands an object to commands as the text "[object Object]". Here every field gets its own variable instead, so a
command can use it without Claude reading the file. Text values are left to Claude Code.

  SessionStart    one line goes into $CLAUDE_ENV_FILE. It loads the fields before each shell command; it holds no value
  PostToolUse     secret values in the output of a shell command are replaced by the name of their variable
  keys FILE       names only, for env-keys.sh
  export FILE     what that line runs; env_guard.py keeps Claude from calling it

A safety net, not a sandbox: the output of a failed command cannot be changed by a hook, and an encoded value is not recognised.
"""
import json
import os
import re
import sys

SECRET = re.compile(r"(?i)pass(?:w|phrase|code|$|_)|pwd|secret|token|credential|(?:^|_|[a-z])key$|(?:^|_)pat$|auth$")
LOGIN = re.compile(r"://[^\s:/@]*:([^\s@/]{3,})@")


def snake(name):
    return re.sub(r"\W+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)).strip("_")


def text(v):
    return v if isinstance(v, str) else "" if v is None else json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def fields(obj, path=()):
    for k, v in obj.items():
        if isinstance(v, dict) and v:
            yield from fields(v, path + (k,))
        else:
            yield path + (k,), text(v)


def as_object(v):
    if isinstance(v, str) and v.lstrip()[:1] == "{":
        try:
            v = json.loads(v)
        except ValueError:
            return None
    return v if isinstance(v, dict) else None


def load(path):
    """[(NAME, whole value as text, None for a text value or [(field, VARIABLE, value)])]; ValueError when it is not JSON."""
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    env = data.get("env") if isinstance(data, dict) else None
    out = []
    for name, v in env.items() if isinstance(env, dict) else ():
        obj = as_object(v)
        out.append((name, text(v), None if obj is None else
                    [(".".join(p), "_".join([snake(name)] + [snake(x) for x in p]).upper(), val) for p, val in fields(obj)]))
    return out


def variables(entries):
    """{VARIABLE: value} that Claude Code does not set itself. A name the user has written out wins over a field."""
    own, out = {n for n, _, _ in entries}, {}
    for name, whole, parts in entries:
        if parts is not None:
            if re.fullmatch(r"[A-Za-z_]\w*", name, re.A):
                out[name] = whole
            for _, var, val in parts:
                if var not in own and re.fullmatch(r"[A-Z_][A-Z0-9_]*", var):
                    out.setdefault(var, val)
    return out


def secrets(path):
    """{value: VARIABLE} of what should not be shown: named like a secret, a login in a URL, or a long random text."""
    out = {}
    try:
        entries = load(path)
    except (OSError, ValueError):
        return out
    for name, whole, parts in entries:
        for var, v in [(name, whole)] if parts is None else [(var, v) for _, var, v in parts]:
            login = LOGIN.search(v)
            if login:
                out.setdefault(login.group(1), var)
            elif len(v) < 6 or re.match(r"[a-z][a-z0-9+.-]*://|[.~]{0,2}/", v) or v.lower() in ("true", "false"):
                continue
            elif SECRET.search(snake(var)) or (len(v) >= 20 and re.fullmatch(r"[\w+/=.~-]+", v) and re.search(r"\d", v) and re.search("[A-Za-z]", v)):
                out.setdefault(v, var)
    return out


def quote(v):
    return "'" + v.replace("\0", "").replace("'", "'\"'\"'") + "'"


def keys(path):
    try:
        entries = load(path)
    except ValueError as e:
        at = " (line %d)" % e.lineno if isinstance(e, json.JSONDecodeError) else ""
        sys.stderr.write("env-keys: %s is not valid JSON%s\n" % (path, at))
        return 1
    own = {n for n, _, _ in entries}
    print("# %s: env" % path)
    for name, whole, parts in entries:
        if parts is None:
            print("%s  text%s  $%s" % (name, "" if whole else ", empty", name))
            continue
        print("%s  json" % name)
        for field, var, v in parts:
            print("  %s%s  %s" % (field, "" if v else "  empty", "$" + var if var not in own else "(no variable: %s is set on its own)" % var))
    return 0


def start(path):
    target = os.environ.get("CLAUDE_ENV_FILE")
    try:
        if not target or not any(parts is not None for _, _, parts in load(path)):
            return
    except (OSError, ValueError):
        return
    line = 'eval "$(%s -IS %s export %s 2>/dev/null)"\n' % tuple(map(quote, (sys.executable or "python3", os.path.abspath(__file__), path)))
    try:
        with open(target, encoding="utf-8") as f:
            if line in f.read():
                return
    except OSError:
        pass
    with open(target, "a", encoding="utf-8") as f:
        f.write(line)


def mask(path, response):
    """The response of the Bash tool with secret values replaced, or None when there are none."""
    found = secrets(path) if isinstance(response, dict) else {}
    if not found:
        return None
    rx = re.compile(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(sorted(map(re.escape, found), key=len, reverse=True)))
    new = {k: rx.sub(lambda m: "[hidden: $%s]" % found[m.group()], v) if k in ("stdout", "stderr") and isinstance(v, str) else v for k, v in response.items()}
    return new if new != response else None


def utf8_streams():
    """Input and output in UTF-8 with plain line ends; Windows would use an old code page."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors=s.errors, newline=None if s is sys.stdin else "\n")


def main(argv):
    utf8_streams()
    if argv[:1] == ["export"]:
        print("\n".join("export %s=%s" % (k, quote(v)) for k, v in variables(load(argv[1])).items()))
        return 0
    if argv[:1] == ["keys"]:
        return keys(argv[1])
    try:
        data = json.load(sys.stdin)
        path = os.path.join(os.path.abspath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()), ".claude", "settings.local.json")
        if data.get("hook_event_name") == "SessionStart":
            start(path)
        elif data.get("hook_event_name") == "PostToolUse":
            new = mask(path, data.get("tool_response"))
            if new:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": new}}))
    except Exception:  # never in the way of the user's work
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
