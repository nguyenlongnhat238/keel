"""Read-only checks of a setup: its state, and what is wrong with it."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import envdocs, layout, tidy
from .generate import git_path
from .planning import folder_trusted, _codemap
from .state import load_state, setup_dir, state_exists
from .undo import list_backups
from .util import BACKUP_DIR, SETUP_DIR, plugin_version, read_text, rel_path, sha256_file

KNOWN_SETTINGS = {"$schema", "permissions", "hooks", "env", "attribution", "includeCoAuthoredBy", "model",
                  "enabledPlugins", "extraKnownMarketplaces", "statusLine", "outputStyle", "cleanupPeriodDays",
                  "enableAllProjectMcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers", "apiKeyHelper",
                  "forceLoginMethod", "spinnerTipsEnabled", "theme", "autoMode", "modelSettings", "disableAllHooks",
                  "alwaysThinkingEnabled", "sandbox", "awsAuthRefresh", "language", "effort"}
AGENT_MODELS = {"opus", "sonnet", "haiku", "fable", "inherit"}
SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{22,}"),
    re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"sk_live_[0-9a-zA-Z]{24,}"),
]


def status(root, scan):
    from .questions import load_bank
    root = Path(root)
    st = load_state(root)
    bank = load_bank()
    phases = [{"id": p["id"], "status": st["phases"].get(p["id"], {}).get("status", "pending")} for p in bank["phases"]]
    files = []
    for dest, rec in sorted(st["files"].items()):
        p = root / dest
        if not p.exists():
            s = "missing"
        elif rec.get("workdata") or rec.get("mode") == "once":
            s = "workdata"
        elif rec.get("kept"):
            s = "kept-user-version"
        elif sha256_file(p) == rec.get("sha256"):
            s = "ok"
        else:
            s = "modified"
        files.append({"dest": dest, "status": s, "phase": rec.get("phase"), "keys": rec.get("keys", []),
                      "mode": rec.get("mode")})
    tv = st.get("template_version")
    return {
        "initialized": state_exists(root),
        "keel_version": plugin_version(),
        "template_version": tv,
        "upgrade_available": bool(tv) and tv != plugin_version(),
        "phases": phases,
        "files": files,
        "last_apply": st.get("last_apply"),
        "backups": list_backups(root)[-5:],
        "folder_trusted": folder_trusted(root),
        "validate": validate(root, scan) if state_exists(root) else None,
    }


def _git_bash_missing():
    """Claude Code runs hooks in Git Bash; the same places as it looks in."""
    if os.path.isfile(os.environ.get("CLAUDE_CODE_GIT_BASH_PATH", "")):
        return False
    git = shutil.which("git")
    return not (git and any((p / "bin/bash.exe").is_file() for p in list(Path(git).resolve().parents)[:3]))


def _env_in_git(root, scan):
    """Env files that git has already, or would take with the next `git add .`. Names only."""
    out = []
    for f in scan.get("env_files", []):
        p = root / f
        if re.search(r"example|sample|template|\.dist$", p.name) or not p.is_file():
            continue

        def git(*args):
            try:
                return subprocess.run(["git", "-C", str(p.parent), *args, "--", p.name], capture_output=True, timeout=10).returncode
            except (OSError, subprocess.SubprocessError):
                return -1
        if git("ls-files", "--error-unmatch") == 0:
            out.append(f"{f}: git tracks this env file, so its values are in the repository; if they are real, run `git rm --cached` on it, "
                       "add it to .gitignore and replace the secrets, since the history keeps them")
        elif git("check-ignore", "-q") == 1:
            out.append(f"{f}: not in .gitignore, so `git add .` would take it")
    return out[:20]


def validate(root, scan):
    root = Path(root)
    problems, warnings = [], []
    setup_rel = rel_path(setup_dir(root), root)
    for rel in (".claude/settings.json", ".mcp.json", layout.place(root, ".claude/keel/hooks/keel-hooks.json"), ".claude/settings.local.json",
                f"{setup_rel}/answers.json", f"{setup_rel}/state.json"):
        p = root / rel
        if p.is_file():
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError as e:
                problems.append(f"{rel}: invalid JSON ({e})")
    settings = read_json_safe(root / ".claude/settings.json") or {}
    if scan.get("windows") and settings.get("hooks") and _git_bash_missing():
        problems.append("Git for Windows was not found. keel's hooks run in its Bash; without it they fail and nothing guards .env files and "
                        "commits. Install it from https://git-scm.com/download/win, or set CLAUDE_CODE_GIT_BASH_PATH to bash.exe")
    for k in settings:
        if k not in KNOWN_SETTINGS:
            warnings.append(f".claude/settings.json: unknown top-level key '{k}' (check Claude Code docs)")
    for ev, entries in (settings.get("hooks") or {}).items():
        for e in entries:
            for h in e.get("hooks", []):
                m = re.search(r'\$CLAUDE_PROJECT_DIR/([^"\s]+)', h.get("command", ""))
                if m:
                    hp = root / m.group(1)
                    if not hp.is_file():
                        problems.append(f"hook {ev}: script missing {m.group(1)}")
                    elif not os.access(hp, os.X_OK):
                        warnings.append(f"hook {ev}: {m.group(1)} not executable")
    for md in [root / "CLAUDE.md"] + [root / r["path"] / "CLAUDE.md" for r in scan.get("repos", []) if r["path"] != "."]:
        if not md.is_file():
            continue
        text = md.read_text(encoding="utf-8")
        n = text.count("\n")
        if n > 150:
            warnings.append(f"{rel_path(md, root)}: {n} lines (> 150)")
        for imp in re.findall(r"(?:^|\s)@([\w./-]+\.md)\b", text):
            if not (md.parent / imp).is_file():
                problems.append(f"{rel_path(md, root)}: @{imp} does not exist")
    if (root / layout.place(root, ".claude/keel/hooks/env_guard.py")).is_file():
        for c in envdocs.conflicts(root, scan)[:10]:
            warnings.append(f"{c['file']}:{c['line']}: tells Claude to read {c['env']}, which the env guard blocks; let a script load it instead")
    st = load_state(root)
    for dest, rec in st["files"].items():
        if rec.get("kept") and dest.startswith(layout.OWN) and layout.still_old(read_text(root / dest) or ""):
            warnings.append(f"{dest}: your version still looks in the old folders (.claude/hooks, ...), where nothing is left; use the new version or a merge")
    warnings += _env_in_git(root, scan)
    old_hooks = layout.git_hooks(st, [git_path(root / r["path"], f"hooks/{h}") for r in scan.get("repos", []) for h in layout.GIT_HOOKS])
    if setup_dir(root) == root / SETUP_DIR:
        for h in [*old_hooks["refresh"], *old_hooks["changed"]]:
            problems.append(f"{rel_path(h, root)}: looks for the secret scanner in the old folder and lets commits through; "
                            f"copy {layout.GIT_HOOK} over it")
    for r in tidy.stale_references(root, layout.old_names(root), set(), set())[:10]:
        warnings.append(f"{r['file']}:{r['line']}: names {r['path']}, which is now {layout.new_place(r['path'])}")
    refs = tidy.unfixed_references(root, load_state(root))
    for r in refs[:10]:
        warnings.append(f"{r['file']}:{r['line']}: still points to {r['path']}, which the clean-up removed")
    if len(refs) > 10:
        warnings.append(f"… and {len(refs) - 10} more references to files the clean-up removed")
    if (root / layout.place(root, ".claude/keel/codemap/codemap.py")).is_file() and not _codemap().find_graphify():
        warnings.append("code map: graphify is not installed on this machine, so lookups use text search only "
                        f"(uv tool install graphifyy=={_codemap().TESTED_GRAPHIFY})")
    agents_dir = root / ".claude/agents"
    if agents_dir.is_dir():
        for a in agents_dir.glob("*.md"):
            fm = re.match(r"^---\n(.*?)\n---\n", a.read_text(encoding="utf-8"), re.S)
            if not fm:
                problems.append(f"{rel_path(a, root)}: missing frontmatter")
                continue
            body = fm.group(1)
            for f in ("name", "description"):
                if not re.search(rf"^{f}:\s*\S", body, re.M):
                    problems.append(f"{rel_path(a, root)}: missing {f}")
            m = re.search(r"^model:\s*(\S+)", body, re.M)
            if m and m.group(1) not in AGENT_MODELS and not m.group(1).startswith("claude-"):
                warnings.append(f"{rel_path(a, root)}: unusual model '{m.group(1)}'")
    if scan.get("root_is_git") and shutil.which("git"):
        for probe in (".claude/settings.local.json", ".claude/.backup/x"):
            r = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", probe], capture_output=True)
            if r.returncode != 0:
                problems.append(f"{probe} is not git-ignored")
    for p in list((root / ".claude").rglob("*")) if (root / ".claude").is_dir() else []:
        rel = rel_path(p, root)
        if not p.is_file() or rel.startswith((BACKUP_DIR, ".claude/.cache")) or rel.endswith("settings.local.json"):
            continue
        text = read_text(p) or ""
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                problems.append(f"{rel}: looks like it contains a secret ({pat.pattern[:20]}…)")
                break
    return {"ok": not problems, "problems": problems, "warnings": warnings}


def read_json_safe(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
