"""Find and inventory a previous Claude / AI-assistant setup, so /keel:setup can compare and inherit the good parts.

Read-only. Never reads settings.local.json or .env values (only notes that they exist).

Sources:
- backup_dir   : copies of an old .claude folder at the root (.claude.bk, .claude-old, claude.bak, ...) or a path the
                 user gave. Their files can be carried into the new .claude/.
- current_dir  : an existing .claude/ that keel does not manage yet (its files stay in place; analysis only).
- repo_dir     : <repo>/.claude and <repo>/CLAUDE.md inside the repositories (analysis only).
- ai_file      : other assistants' instructions (AGENTS.md, .cursorrules, .cursor/rules, copilot-instructions, ...).
Plus git history of those files, for "what changed and why".
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

from .util import read_json, read_text

BACKUP_RE = re.compile(r"^\.?claude[._-].+$", re.I)
NOT_BACKUP = {".claude-plugin"}
CLAUDE_MD_BACKUP_RE = re.compile(r"^CLAUDE\.md\..+$", re.I)
AI_FILES = ["AGENTS.md", "CLAUDE.local.md", ".cursorrules", ".windsurfrules", "GEMINI.md",
            ".github/copilot-instructions.md", ".clinerules"]
AI_DIRS = [".cursor/rules", ".clinerules", ".windsurf/rules", ".github/instructions"]
MANAGED_MARK = re.compile(r"generated-by: (keel|projkit)")
MAX_FILE = 200_000
# category -> sub paths inside a .claude-like dir that may be carried over verbatim
CARRY = {
    "custom": ["agents", "skills", "commands", "output-styles"],
    "rules": ["rules"],
    "workdata": ["memories", "plans", "backlog", "decisions", "WORKLOG.md"],
}
SKIP_PARTS = {".backup", ".cache", "setup", "settings.local.json", "__pycache__"}


def _git(path, *args):
    if not shutil.which("git"):
        return None
    try:
        r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _is_managed(p):
    txt = read_text(p) if p.is_file() and p.stat().st_size < MAX_FILE else None
    return bool(txt and MANAGED_MARK.search(txt[:600]))


def _rel(p, base):
    return str(Path(os.path.relpath(p, base))).replace(os.sep, "/")


def _files(d):
    out = []
    for p in sorted(d.rglob("*")):
        if p.is_file() and not (set(p.relative_to(d).parts) & SKIP_PARTS):
            out.append(p)
    return out


def _settings_summary(path):
    s = read_json(path) if path.is_file() else None
    if not isinstance(s, dict):
        return None
    perms = s.get("permissions") or {}
    return {
        "allow": perms.get("allow") or [], "ask": perms.get("ask") or [], "deny": perms.get("deny") or [],
        "hooks": sorted((s.get("hooks") or {}).keys()),
        "plugins": sorted((s.get("enabledPlugins") or {}).keys()),
        "keys": sorted(k for k in s.keys() if k not in ("permissions", "hooks", "enabledPlugins", "env")),
        "env_keys": sorted((s.get("env") or {}).keys()),  # names only
    }


def inventory(d, root, managed_ok=False):
    """What an old .claude-like dir (or the folder holding one) contains."""
    d = Path(d)
    claude = d / ".claude" if (d / ".claude").is_dir() and d.name != ".claude" else d
    inv = {"path": _rel(d, root), "claude_md": None, "files": {}, "settings": None,
           "settings_local": (claude / "settings.local.json").is_file(), "mcp_json": None, "docs": [], "managed": []}
    for cand in (d / "CLAUDE.md", claude / "CLAUDE.md", d.parent / "CLAUDE.md" if d.name == ".claude" else None):
        if cand and cand.is_file():
            inv["claude_md"] = _rel(cand, root)
            inv["claude_md_lines"] = len((read_text(cand) or "").splitlines())
            break
    for cat, subs in CARRY.items():
        for sub in subs:
            p = claude / sub
            items = [p] if p.is_file() else (_files(p) if p.is_dir() else [])
            for f in items:
                if f.stat().st_size > MAX_FILE:
                    continue
                if not managed_ok and _is_managed(f):
                    inv["managed"].append(_rel(f, root))
                    continue
                inv["files"].setdefault(cat, []).append(_rel(f, claude))
    inv["settings"] = _settings_summary(claude / "settings.json")
    for m in (d / ".mcp.json", claude / ".mcp.json"):
        if m.is_file():
            j = read_json(m) or {}
            inv["mcp_json"] = sorted((j.get("mcpServers") or {}).keys())
    inv["docs"] = [_rel(p, claude) for p in sorted(claude.glob("*.md")) if p.name not in ("CLAUDE.md", "WORKLOG.md")
                   and (managed_ok or not _is_managed(p))]
    inv["counts"] = {k: len(v) for k, v in inv["files"].items()}
    return inv


def _summary_line(inv, lang="vi"):
    parts = []
    if inv.get("claude_md"):
        parts.append("CLAUDE.md")
    words = {"agents": "agent", "skills": "skill", "commands": "command", "rules": "rule",
             "memories": "memory", "plans": "plan", "backlog": "backlog"}
    counts = {}
    for cat_files in inv.get("files", {}).values():
        for f in cat_files:
            top = f.split("/", 1)[0]
            key = top if top in words else None
            if key == "skills":
                counts.setdefault(key, set()).add(f.split("/")[1] if "/" in f else f)
            elif key:
                counts.setdefault(key, set()).add(f)
            elif f == "WORKLOG.md":
                counts.setdefault("WORKLOG", set()).add(f)
    for k in ("agents", "skills", "commands", "rules", "memories", "plans", "backlog"):
        if counts.get(k):
            parts.append(f"{len(counts[k])} {words[k]}")
    if counts.get("WORKLOG"):
        parts.append("WORKLOG")
    if inv.get("settings"):
        parts.append("settings")
    if inv.get("docs"):
        parts.append(f"{len(inv['docs'])} doc")
    return f"{inv['path']} ({', '.join(parts)})" if parts else inv["path"]


def find_sources(root, repos=None, extra_paths=None, managed_files=None):
    root = Path(root)
    managed_files = set(managed_files or [])
    sources = []
    if root.is_dir():
        for e in sorted(root.iterdir(), key=lambda p: -p.stat().st_mtime):
            if e.name in NOT_BACKUP:
                continue
            if e.is_dir() and BACKUP_RE.match(e.name):
                sources.append({"kind": "backup_dir", "carry": True, **inventory(e, root)})
            elif e.is_file() and CLAUDE_MD_BACKUP_RE.match(e.name):
                sources.append({"kind": "ai_file", "carry": False, "path": e.name})
    for p in extra_paths or []:
        q = Path(p) if os.path.isabs(p) else root / p
        if q.is_dir():
            sources.append({"kind": "backup_dir", "carry": True, "user_given": True, **inventory(q, root)})
        elif q.is_file():
            sources.append({"kind": "ai_file", "carry": False, "user_given": True, "path": _rel(q, root)})
    cur = root / ".claude"
    if cur.is_dir():
        inv = inventory(cur, root)
        for cat in list(inv["files"]):
            inv["files"][cat] = [f for f in inv["files"][cat] if f".claude/{f}" not in managed_files]
            if not inv["files"][cat]:
                del inv["files"][cat]
        inv["counts"] = {k: len(v) for k, v in inv["files"].items()}
        if inv["files"] or (inv.get("claude_md") and inv["claude_md"] not in managed_files and not _is_managed(root / inv["claude_md"])):
            sources.append({"kind": "current_dir", "carry": False, **inv})
    for f in AI_FILES:
        if (root / f).is_file():
            sources.append({"kind": "ai_file", "carry": False, "path": f})
    for dname in AI_DIRS:
        if (root / dname).is_dir():
            sources.append({"kind": "ai_file", "carry": False, "path": dname + "/"})
    for r in repos or []:
        if r.get("path") in (None, "."):
            continue
        rp = root / r["path"]
        if (rp / ".claude").is_dir() or ((rp / "CLAUDE.md").is_file() and not _is_managed(rp / "CLAUDE.md")
                                         and f'{r["path"]}/CLAUDE.md' not in managed_files):
            sources.append({"kind": "repo_dir", "carry": False, **inventory(rp, root)})
        for f in AI_FILES:
            if (rp / f).is_file():
                sources.append({"kind": "ai_file", "carry": False, "path": f'{r["path"]}/{f}'})
    return sources


def history(root, repos=None, limit=30):
    """Git history of Claude/AI instruction files, per repo (empty when they were never committed)."""
    root = Path(root)
    paths = ["CLAUDE.md", ".claude", "AGENTS.md", ".cursorrules", ".cursor", ".github/copilot-instructions.md"]
    targets = [("." if (root / ".git").exists() else None)] + [r["path"] for r in repos or [] if r.get("path") != "."]
    out = {}
    for t in [t for t in targets if t]:
        log = _git(root / t, "log", "-n", str(limit), "--date=short", "--format=%ad %h %s", "--", *paths)
        if log:
            out[t] = log.splitlines()
    return out


def summary(scan_like, sources):
    found = [s for s in sources]
    return {
        "found": bool(found),
        "list": "; ".join(_summary_line(s) if "files" in s else s["path"] for s in found[:5]) or "",
        "carry_sources": [s["path"] for s in found if s.get("carry")],
    }


def carry_files(root, sources, categories):
    """(src_abs, dest_rel) pairs to copy into .claude/, newest source first, first one wins per dest."""
    root = Path(root)
    out, seen = [], set()
    for s in sources:
        if not s.get("carry"):
            continue
        base = root / s["path"]
        claude = base / ".claude" if (base / ".claude").is_dir() and base.name != ".claude" else base
        for cat in categories:
            for rel in s.get("files", {}).get(cat, []):
                dest = f".claude/{rel}"
                if dest in seen:
                    continue
                seen.add(dest)
                out.append((claude / rel, dest, cat))
    return out


def legacy_permissions(root, sources):
    allow, ask, deny = [], [], []
    for s in sources:
        st = s.get("settings") if s.get("carry") else None
        if st:
            allow += st["allow"]
            ask += st["ask"]
            deny += st["deny"]
    return allow, ask, deny


PRE_SKIP = {".cache", ".backup", "settings.local.json", "__pycache__"}


def _pre_backup_files(claude):
    """What the user had before setup. keel's own answers are in .claude/keel/setup/ from the first question on."""
    ours = {claude / d / n for d in ("keel/setup", "setup") for n in ("answers.json", "state.json")}
    return [p for p in claude.rglob("*") if p.is_file() and p not in ours and not (set(p.relative_to(claude).parts) & PRE_SKIP)]


def pre_backup_info(root, applied):
    """An existing .claude/ that keel did not create: offer a full copy before setup touches anything."""
    c = Path(root) / ".claude"
    if applied or not c.is_dir():
        return {"suggested": False}
    files = _pre_backup_files(c)
    if not files:
        return {"suggested": False}
    return {"suggested": True, "files": len(files),
            "extra": [n for n in ("CLAUDE.md", ".mcp.json", "CLAUDE.local.md") if (Path(root) / n).is_file()],
            "existing_backups": sorted(e.name for e in Path(root).iterdir() if e.is_dir() and BACKUP_RE.match(e.name)
                                       and e.name not in NOT_BACKUP)}


def pre_backup(root, dry_run=True, stamp=None):
    """Copy .claude/ (+ root CLAUDE.md/.mcp.json) to .claude.bk-<stamp>/; settings.local.json stays in place only."""
    import datetime
    root = Path(root)
    stamp = stamp or datetime.datetime.now().strftime("%Y%m%d-%H%M")
    dest = root / f".claude.bk-{stamp}"
    c = root / ".claude"
    plan = _pre_backup_files(c)
    extra = [root / n for n in ("CLAUDE.md", ".mcp.json", "CLAUDE.local.md") if (root / n).is_file()]
    res = {"dry_run": dry_run, "to": dest.name, "files": len(plan) + len(extra),
           "not_copied": [".claude/settings.local.json (secrets stay only in the original)"]
           if (c / "settings.local.json").exists() else []}
    if dry_run:
        return res
    if dest.exists():
        raise SystemExit(f"{dest.name} already exists")
    for p in plan:
        t = dest / p.relative_to(c)
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, t)
    for p in extra:
        shutil.copy2(p, dest / p.name)
    if (root / ".git").exists():  # never let the copy be committed by accident (local-only exclude)
        ex = root / ".git" / "info" / "exclude"
        ex.parent.mkdir(parents=True, exist_ok=True)
        cur = ex.read_text(encoding="utf-8") if ex.exists() else ""
        if "/.claude.bk-*/" not in cur:
            ex.write_text(cur + ("" if cur.endswith("\n") or not cur else "\n") + "/.claude.bk-*/\n", encoding="utf-8")
            res["excluded_in"] = ".git/info/exclude"
    return res
