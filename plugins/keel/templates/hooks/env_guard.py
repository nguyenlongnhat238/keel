#!/usr/bin/env python3
"""PreToolUse hook: stop Claude from reading/modifying env and secret files.

Exit 2 (stderr shown to Claude) blocks the call. Only key names may be listed,
via the keys helper (.claude/hooks/env-keys.sh).
"""
import fnmatch
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402

PATH_TOOLS = {"Read": "file_path", "Edit": "file_path", "Write": "file_path",
              "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}

# An env-file-looking token in a shell command: .env, .env.local, prod.env (with optional dir prefix)
ENV_TOKEN = re.compile(r"(?<![\w.-])((?:[^\s'\"`;&|<>()=]*/)?(?:\.env(?:\.[\w.-]+)?|[\w.-]+\.env))(?![\w.-])")

_ROOT = r'(?:"\$\{?CLAUDE_PROJECT_DIR\}?"|"\$\{?CLAUDE_PROJECT_DIR\}?|\$\{?CLAUDE_PROJECT_DIR\}?)'
HELPER_CMD = re.compile(
    r'^\s*(?:(?:ba|z)?sh\s+)?'
    r'(?:' + _ROOT + r'/|/?(?:[\w.~-]+/)*)'
    r'\.claude/hooks/env-keys\.sh"?'
    r'(?:\s+"?[\w./@~+-]+"?)*\s*$')


def block(cfg, target):
    helper = cfg["env"]["keys_helper"]
    sys.stderr.write(lib.t(cfg, "env_blocked", target=target, helper=helper) + "\n")
    sys.exit(2)


def path_blocked(path, cfg, project, cwd):
    rel = lib.rel_to_project(path, project, cwd)
    if lib.is_env_file(rel, cfg):
        return True
    extra = [os.path.normpath(p) for p in cfg.get("extra_protected_paths", [])]
    return os.path.normpath(rel) in extra


def bash_hit(command, cfg):
    if "\n" not in command and HELPER_CMD.match(command):
        return None
    env = cfg["env"]
    for m in ENV_TOKEN.finditer(command):
        tok = m.group(1)
        if lib.match_glob(tok, env["protected_globs"]) and not lib.match_glob(tok, env["allowed_globs"]):
            return tok
    flat = command.replace("./", "")
    for p in cfg.get("extra_protected_paths", []):
        if os.path.normpath(p).replace("./", "") in flat:
            return p
    return None


def main():
    project = lib.project_dir()
    cfg = lib.load_config(project)
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError:
        sys.stderr.write(lib.t(cfg, "bad_json") + "\n")
        return 2
    tool = data.get("tool_name")
    ti = data.get("tool_input") or {}
    cwd = data.get("cwd") or project
    if not isinstance(ti, dict):
        return 0

    if tool in PATH_TOOLS:
        p = ti.get(PATH_TOOLS[tool])
        if isinstance(p, str) and p and path_blocked(p, cfg, project, cwd):
            block(cfg, p)
    elif tool == "Grep":
        p = ti.get("path")
        if isinstance(p, str) and p and path_blocked(p, cfg, project, cwd):
            block(cfg, p)
        g = ti.get("glob")
        if isinstance(g, str) and g:
            allowed = cfg["env"]["allowed_globs"]
            if re.search(r"\.env(?![A-Za-z0-9_])", g) and not any(
                    fnmatch.fnmatchcase(g, a) for a in allowed):
                block(cfg, g)
    elif tool == "Bash":
        c = ti.get("command")
        if isinstance(c, str):
            hit = bash_hit(c, cfg)
            if hit:
                block(cfg, hit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
