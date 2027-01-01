"""Where keel keeps its own files, and what a plan does with files keel wrote earlier: moved, or no longer written.

keel's own files live in `.claude/keel/` (hooks, templates, memdb, codemap, setup). Up to 0.12 each of these was a folder
directly in `.claude/`; `apply` moves them, after the user has seen the plan. Until then the old places keep working."""
import os
import re
import shutil
import time
from pathlib import Path

from .state import OLD_SETUP_DIR, SETUP_FILES, setup_dir
from .util import SETUP_DIR, TEMPLATES, read_text, sha256_file, write_text

OWN = ".claude/keel/"
FOLDERS = ("hooks", "templates", "memdb", "codemap")
OLD = tuple(f".claude/{f}/" for f in FOLDERS)
GIT_HOOK = OWN + "hooks/git-pre-commit.sh"
GIT_HOOKS = ("pre-commit", "pre-push")   # one script serves both, it looks at its own name
FORWARD_MARK = "keel: forwards to .claude/keel/hooks"  # also in _keel_hooklib.py
FORWARDER = f'''#!/usr/bin/env python3
# generated-by: keel
# {FORWARD_MARK}
"""A Claude Code session that was open while keel moved its hooks still calls this path until it reads settings.json again.
Python ends with exit code 2 when a script is missing, and for a PreToolUse hook that blocks the call. Removed by keel after a day."""
import os
import runpy
import sys

here = os.path.dirname(os.path.abspath(__file__))
new = os.path.join(os.path.dirname(here), "keel", "hooks", os.path.basename(__file__))
if os.path.isfile(new):
    sys.argv[0] = new
    runpy.run_path(new, run_name="__main__")
'''
GIT_HOOK_MARK, GIT_HOOK_DIR = "Installed by /keel:setup", OWN + "hooks"


def new_place(rel):
    return OWN + rel[len(".claude/"):] if rel.startswith(OLD) else rel


def place(root, rel):
    """A file of keel's as it is on disk now: `.claude/keel/x`, or `.claude/x` in a project set up before the move."""
    old = ".claude/" + rel[len(OWN):]
    return old if not (Path(root) / rel).is_file() and (Path(root) / old).is_file() else rel


def old_names(root):
    """Former names of keel's files in this project, where nothing is left under them."""
    root = Path(root)
    new = [_rel(p, root) for f in FOLDERS for p in (root / OWN / f).rglob("*") if p.is_file() and p.suffix != ".pyc"]
    return {old for old in (".claude/" + n[len(OWN):] for n in new) if not (root / old).exists() or _is_forwarder(root / old)}


def moves(root, state, dests):
    """{old: new}: files keel wrote (and tracks) in an old folder and still writes. Files of the user's own never move."""
    root = Path(root)
    return {rel: new_place(rel) for rel, rec in sorted(state["files"].items())
            if rel.startswith(OLD) and rec.get("mode") in ("file", "copy") and new_place(rel) in dests
            and (root / rel).is_file() and not (root / new_place(rel)).exists()}


def relocate(value, moved, root):
    """The same JSON value with the paths of moved files updated, e.g. in a hook entry whose timeout the user changed."""
    if isinstance(value, dict):
        return {k: relocate(v, moved, root) for k, v in value.items()}
    if isinstance(value, list):
        return [relocate(v, moved, root) for v in value]
    if isinstance(value, str) and ".claude/" in value:
        for old, new in moved.items():  # only paths of this project: not /other/project/.claude/hooks/env_guard.py
            value = re.sub(r"(^|[\s\"'(=]|\$\{?CLAUDE_PROJECT_DIR(?::-[^}]*)?\}?\"?/|(?<![\w.])\./|" + re.escape(f"{root}/") + ")"
                           + re.escape(old) + r"(?![\w-]|\.\w)", lambda m: m.group(1) + new, value)
    return value


HOOK_PATH = '"$CLAUDE_PROJECT_DIR/.claude/keel/hooks/%s"'
OLD_HOOK = re.compile(r'(?:python3?|py -3) ("\$CLAUDE_PROJECT_DIR/\.claude/keel/hooks/(\w+\.py)")')
EDITS = "Read|Grep|Glob|Edit|Write|MultiEdit|NotebookEdit|Bash"
OLD_MATCHERS = {("env_guard.py", EDITS), ("secret_scan.py", "Bash"), ("settings_env.py", "Bash")}


def hook_command(script):
    """run.sh finds Python: settings.json is shared, and its name differs between machines."""
    return f"sh {HOOK_PATH % 'run.sh'} {HOOK_PATH % script}"


def modern_hooks(value):
    """The same JSON value with keel's hooks as 0.17 writes them: started by run.sh, and for the PowerShell tool as well.
    Before a merge, so that an entry the user changed (a timeout) is updated and not added a second time."""
    if isinstance(value, list):
        return [modern_hooks(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {k: modern_hooks(v) for k, v in value.items()}
    old = OLD_HOOK.fullmatch(out["command"]) if isinstance(out.get("command"), str) else None
    if old:
        out["command"] = hook_command(old.group(2))
    scripts = [Path(h["command"].rstrip('"')).name for h in out.get("hooks") or [] if isinstance(h, dict) and isinstance(h.get("command"), str)] \
        if isinstance(out.get("hooks"), list) else []
    if len(scripts) == 1 and (scripts[0], out.get("matcher")) in OLD_MATCHERS:
        out["matcher"] += "|PowerShell"
    return out


def _group(rel):
    """.claude/skills/tdd/x/y.md -> .claude/skills/tdd: a skill goes or stays as a whole; keel's own files one by one."""
    parts = Path(rel).parts
    return "/".join(parts[:3]) if parts[:2] == (".claude", "skills") and len(parts) > 3 else rel


def retired(root, state, dests, moved, settings):
    """{"remove": {path: sha}, "kept": [{path, reason}]}: copied third-party skills no longer chosen, and scripts of keel's
    that this setup does not use any more.

    Only files keel tracks and nobody changed; with anything of the user's in a skill folder, that whole skill stays."""
    root, groups = Path(root), {}
    for rel, rec in state["files"].items():
        ours = rec.get("section") == "vendor" or rel.startswith(OLD) or rel.startswith(OWN)
        if ours and rec.get("mode") in ("file", "copy") and rel not in dests and rel not in moved and (root / rel).is_file():
            groups.setdefault(_group(rel), []).append(rel)
    out = {"remove": {}, "kept": []}
    notices = groups.pop(".claude/THIRD-PARTY-NOTICES.md", [])

    def same(f):
        return not state["files"][f].get("kept") and sha256_file(root / f) == state["files"][f].get("sha256")

    for name, files in sorted(groups.items()):
        there = {_rel(p, root) for p in (root / name).rglob("*") if not p.is_dir()} if (root / name).is_dir() else set(files)
        reason = ("has files of yours" if there - set(files) else "you changed it" if not all(map(same, files)) else
                  "still used in .claude/settings.json" if any(f in settings for f in files) else None)  # a hook without its script blocks
        if reason:
            out["kept"].append({"path": name, "reason": reason})
        else:
            out["remove"].update({f: sha256_file(root / f) for f in sorted(files)})
    if not any(k["path"].startswith(".claude/skills/") for k in out["kept"]):  # the notices stay as long as a copied skill does
        out["remove"].update({f: sha256_file(root / f) for f in notices if same(f)})
    return out


def _rel(p, root):
    return Path(os.path.relpath(p, root)).as_posix()


# ------------------------------------------------------------------ apply
def copy_to_new_places(root, state, moved, backup):
    """First half: copies, so that nothing is missing if `apply` stops half-way. Returns the files it created."""
    root, created = Path(root), []
    old_setup = root / OLD_SETUP_DIR
    if setup_dir(root) == old_setup:
        for p in _setup_files(old_setup):
            rel = p.relative_to(old_setup).as_posix()
            backup(_rel(p, root))
            dst = root / SETUP_DIR / ("base/" + new_place(rel[len("base/"):]) if rel.startswith("base/") else rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            created.append(_rel(dst, root))
    for old, new in moved.items():
        backup(old)
        (root / new).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / old, root / new)
        state["files"][new] = state["files"].pop(old)
        created.append(new)
    return created


def _setup_files(d):
    return [p for p in [d / n for n in SETUP_FILES] + sorted((d / "base").rglob("*")) if p.is_file()]


def remove_old_places(root, moved):
    """Second half, after settings.json names the new places. Returns the folders that may be empty now."""
    root, dirs, old_setup = Path(root), set(), Path(root) / OLD_SETUP_DIR
    gone = [root / old for old in moved] + (_setup_files(old_setup) if setup_dir(root) != old_setup else [])
    forward = {root / old for old in forwarders(moved)}
    for p in gone:
        if p in forward:  # written over the old script: it is never missing, not even for a moment
            write_text(p, FORWARDER)
        else:
            p.unlink()
        dirs.add(p.parent)
        dirs |= drop_pycache(p)
    return dirs


def _is_forwarder(p):
    return p.suffix == ".py" and p.is_file() and not p.is_symlink() and FORWARD_MARK in (read_text(p) or "")[:300]


def forwarders(moved):
    """The moved files that leave a small script under their old name: the hooks."""
    return [old for old in moved if old.startswith(".claude/hooks/") and old.endswith(".py") and not Path(old).name.startswith("_")]


def drop_forwarders(root, age=86400):
    """Those from an earlier move; the hooks at the start of a session do the same (`drop_forwarders` in _keel_hooklib.py)."""
    dirs = set()
    for p in (Path(root) / ".claude/hooks").glob("*.py"):
        if _is_forwarder(p) and time.time() - p.stat().st_mtime > age:
            p.unlink()
            dirs.add(p.parent)
    return dirs


def drop_pycache(script):
    d = script.parent / "__pycache__"
    if script.suffix != ".py" or not d.is_dir():
        return set()
    for c in d.glob(f"{script.stem}.*.pyc"):
        c.unlink()
    return {d}


# ------------------------------------------------------------------ the copies in <repo>/.git/hooks
def git_hooks(state, hooks):
    """{"refresh": {path: sha}, "changed": [path]}: installed git hooks of keel's that are out of date. `refresh` = byte
    for byte what an earlier version wrote. An old one looks for the scanner in the old folder and lets every commit
    through when it is not there."""
    want, out = read_text(TEMPLATES / "hooks/git-pre-commit.sh"), {"refresh": {}, "changed": []}
    ours = {r.get("generated_sha") for d, r in state["files"].items() if new_place(d) == GIT_HOOK} - {None}
    for hook in hooks:
        text = read_text(hook) if hook and Path(hook).is_file() else None
        if text and GIT_HOOK_MARK in text and text != want:
            sha = sha256_file(hook)
            if sha in ours:
                out["refresh"][str(hook)] = sha
            elif GIT_HOOK_DIR not in text:
                out["changed"].append(str(hook))
    return out


def refresh_git_hooks(todo):
    done = []
    for hook, sha in todo.items():
        if sha256_file(hook) == sha:
            write_text(hook, read_text(TEMPLATES / "hooks/git-pre-commit.sh"))
            os.chmod(hook, 0o755)
            done.append(hook)
    return done


def still_old(text):
    """Does a script the user kept still look in the old folders?"""
    return any(o in text for o in OLD) or bool(re.search(r"[\"']\.claude[\"'],\s*[\"'](?:%s)[\"']" % "|".join(FOLDERS), text))
