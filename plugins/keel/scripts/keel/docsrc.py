"""Existing project documentation: inventory, text extraction, and optional clean-up of a root docs folder.

The source's own docs are the most trusted context (before a previous AI setup, before inference from code).
Read-only except `cleanup`, which backs everything up first and only touches a docs folder that is not inside
any git repository.
"""
import html
import os
import re
import shutil
import zipfile
from pathlib import Path

from .state import setup_dir
from .util import BACKUP_DIR, is_backup_dir, iso, read_json, read_text, write_json

DOC_DIRS = ["docs", "doc", "documentation", "wiki", "adr", "decisions", "design", "specs", "spec", "requirements"]
TEXT_EXT = {".md", ".mdx", ".markdown", ".rst", ".txt", ".adoc", ".org"}
OFFICE_EXT = {".docx", ".pptx", ".xlsx"}
READ_EXT = TEXT_EXT | OFFICE_EXT | {".pdf"}
API_GLOBS = ["openapi*.y*ml", "openapi*.json", "swagger*.y*ml", "swagger*.json"]
ROOT_FILES = re.compile(r"^(README|CONTRIBUTING|ARCHITECTURE|DESIGN|OVERVIEW|GLOSSARY|SECURITY|DEPLOY(MENT)?|SETUP|RUNBOOK|"
                        r"ONBOARDING|CHANGELOG|HISTORY)(\.[\w.]+)?$", re.I)
SKIP = {"node_modules", ".git", "vendor", "dist", "build", ".venv", "venv", "__pycache__", "target", ".claude", ".next",
        ".nuxt", "coverage", ".cache", "Pods", ".dart_tool", ".idea", ".vscode"}
SKIP_FILE = re.compile(r"(^|/)(LICEN[CS]E|CODE_OF_CONDUCT)(\.|$)|\.env|settings\.local\.json", re.I)
MANAGED = re.compile(r"generated-by: (keel|projkit)")
MAX_LIST = 300
SENSITIVE = re.compile(r"h[ợo]p[\s_-]*[đd][ồo]ng|contract|nda|invoice|h[oó]a[\s_-]*[đd][ơo]n|b[aá]o[\s_-]*gi[aá]|"
                       r"quotation|pricing|salary|l[ưu][ơo]ng|cccd|passport|bank", re.I)


# parts of a .claude/ folder that are configuration, runtime data or work history, not documentation
CLAUDE_NOT_DOCS = {"agents", "skills", "commands", "output-styles", "keel", "hooks", "setup", "templates", "memdb", "codemap", "data", "export",
                   "decisions", "rules", "worktrees", "plugins", "projects", "todos", "agent-memory", "agent-memory-local",
                   "scripts", "statsig", "shell-snapshots", "logs"}
HISTORY_DIRS = {"memories": "memory", "memory": "memory", "plans": "plan", "plan": "plan",
                "worklog": "worklog", "worklogs": "worklog", "backlog": "backlog", "backlogs": "backlog"}
HISTORY_FILES = re.compile(r"^(?:(memory|memories)|(plans?)|(work[-_ ]?logs?)|(backlogs?))\.(md|markdown|txt)$", re.I)


def history_files(claude):
    """[(path, kind)] of memories, plans, worklogs and backlogs in a .claude-like folder, whatever the common spelling."""
    claude, out = Path(claude), []
    if not claude.is_dir():
        return out
    for e in sorted(claude.iterdir()):
        if e.is_symlink():
            continue
        m = HISTORY_FILES.match(e.name) if e.is_file() else None
        if m:
            out.append((e, "memory" if m.group(1) else "plan" if m.group(2) else "worklog" if m.group(3) else "backlog"))
        elif e.is_dir() and e.name.lower() in HISTORY_DIRS:
            out += [(p, HISTORY_DIRS[e.name.lower()]) for p in sorted(e.rglob("*"))
                    if p.is_file() and not p.is_symlink() and p.name != ".gitkeep"]
    return out


def claude_docs(root):
    """Documents the user keeps inside .claude/ that keel did not write: they get integrated into keel's own docs.

    kind: doc | rule (loaded by Claude Code at session start) | claude_md. After the first apply `.claude/docs/` is keel's
    own docs folder, so new files there are where they belong."""
    root = Path(root)
    c = root / ".claude"
    if not c.is_dir():
        return []
    state = read_json(setup_dir(root) / "state.json") or {}
    tracked = set(state.get("files") or {})
    history = {p for p, _ in history_files(c)}
    out = []
    for p in sorted(c.rglob("*")):
        rel, parts = _rel(p, root), p.relative_to(c).parts
        if (not p.is_file() or p.is_symlink() or p in history or rel in tracked or any(x.startswith(".") for x in parts)
                or p.suffix.lower() not in READ_EXT or SKIP_FILE.search(rel) or p.name.lower().endswith(".local.md")
                or set(parts[:-1]) & SKIP or any(is_backup_dir(x, n == 0) for n, x in enumerate(parts[:-1]))):
            continue
        kind = "claude_md" if parts == ("CLAUDE.md",) else "rule" if parts[0] == "rules" else "doc"
        if kind == "doc" and (parts[0] in CLAUDE_NOT_DOCS or (parts[0] == "docs" and state.get("last_apply"))
                              or parts[:2] == ("docs", "source")):
            continue
        if _title(p) is None:  # written by keel
            continue
        out.append({"path": rel, "kind": kind, "title": _title(p), "size": p.stat().st_size})
    return out


def _rel(p, root):
    return Path(os.path.relpath(p, root)).as_posix()


def _title(path):
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        txt = read_text(path) or ""
        if MANAGED.search(txt[:600]):
            return None  # written by keel itself
        for line in txt.splitlines()[:40]:
            s = line.strip()
            if s.startswith("#"):
                return s.lstrip("# ").strip()[:120]
            if s and not s.startswith(("<!--", "---", "[!", "![", "<")):
                return s[:120]
    return path.stem.replace("_", " ").replace("-", " ")[:120]


def _in_repo(path, repo_abs):
    return next((r for r in repo_abs if path == r or r in path.parents), None)


def inventory(root, repos):
    root = Path(root)
    repo_abs = {(root / r["path"]).resolve(): r["path"] for r in repos}
    root_is_git = (root / ".git").exists()
    seen, items = set(), []
    ours = set((read_json(setup_dir(root) / "state.json") or {}).get("files") or {})  # e.g. keel's docs/README.md

    def add(p, origin):
        p = p.resolve()
        if p in seen or not p.is_file() or SKIP_FILE.search(_rel(p, root)) or _rel(p, root) in ours:
            return
        ext = p.suffix.lower()
        if ext not in READ_EXT and not any(p.match(g) for g in API_GLOBS):
            return
        title = _title(p)
        if title is None:
            return
        seen.add(p)
        repo = _in_repo(p, repo_abs)
        rel = _rel(p, root)
        items.append({
            "path": rel, "type": ext.lstrip(".") or "file", "title": title, "size": p.stat().st_size,
            "repo": repo_abs.get(repo) if repo else None, "origin": origin,
            "in_git": bool(repo) or root_is_git,
            "sensitive": bool(SENSITIVE.search(rel)),
            "read_with": "Read" if ext in TEXT_EXT or ext == ".pdf" or ext in (".yaml", ".yml", ".json") else "doc-text",
        })

    def walk_dir(d, origin, depth=4):
        if not d.is_dir():
            return
        for dp, dns, fns in os.walk(d):
            rel_depth = len(Path(dp).relative_to(d).parts)
            dns[:] = [x for x in dns if x not in SKIP and not x.startswith(".") and rel_depth < depth]
            for fn in sorted(fns):
                add(Path(dp) / fn, origin)

    bases = [(root, "root")] + [(root / r["path"], "repo") for r in repos if r["path"] != "."]
    for base, origin in bases:
        if not base.is_dir():
            continue
        for e in sorted(base.iterdir()):
            if e.is_file() and ROOT_FILES.match(e.name):
                add(e, origin)
        for dn in DOC_DIRS:
            walk_dir(base / dn, origin)
        for g in API_GLOBS:
            for p in base.glob(g):
                add(p, origin)
    walk_dir(root / ".claude/docs/source", "moved", depth=6)  # originals moved here by an earlier clean-up
    for d in claude_docs(root):
        if d["kind"] != "rule":  # rules are instructions, listed separately
            add(root / d["path"], "claude")
    # priority: docs written for humans about the project first, changelog last
    def rank(it):
        name = it["path"].lower()
        r = 3
        if re.search(r"(^|/)(docs?|documentation|wiki|specs?|requirements|design|source)/", name):
            r = 0
        elif re.search(r"readme|architecture|overview|design|glossary|onboarding", name):
            r = 1
        elif re.search(r"adr|decisions|contributing|deploy|runbook|setup", name):
            r = 2
        if "changelog" in name or "history" in name:
            r = 4
        return (r, it["repo"] or "", it["path"])
    items.sort(key=rank)
    return items[:MAX_LIST]


def outside_dirs(root, items):
    """Root-level doc folders that are not inside any git repository (candidates for clean-up)."""
    root = Path(root)
    if (root / ".git").exists():
        return []
    out = {}
    for it in items:
        if it["repo"] is None and not it["in_git"]:
            top = it["path"].split("/", 1)[0]
            if top in DOC_DIRS and (root / top).is_dir():
                out.setdefault(top, 0)
                out[top] += 1
    return [{"dir": d, "files": n} for d, n in sorted(out.items())]


def summary(items, root):
    outside = outside_dirs(root, items)
    return {
        "found": bool(items),
        "count": len(items),
        "list": ", ".join(it["path"] for it in items[:6]) + ("…" if len(items) > 6 else ""),
        "outside_repo_dirs": outside,
        "outside_list": ", ".join(f'{o["dir"]}/ ({o["files"]})' for o in outside),
        "sensitive": [it["path"] for it in items if it["sensitive"]],
    }


# ---------------------------------------------------------------------- text extraction (stdlib)
def _xml_text(xml, para_tags):
    xml = re.sub(r"<(%s)\b[^>]*/?>" % "|".join(para_tags), "\n", xml)
    xml = re.sub(r"<w:tab/>|<a:tab/>", "\t", xml)
    txt = html.unescape(re.sub(r"<[^>]+>", "", xml))
    return re.sub(r"\n{3,}", "\n\n", txt).strip()


def extract_text(path, max_chars=60000):
    p = Path(path)
    ext = p.suffix.lower()
    if SKIP_FILE.search(p.name):
        raise SystemExit("refused: env/secret file")
    if ext in TEXT_EXT or ext in (".yaml", ".yml", ".json"):
        txt = read_text(p) or ""
    elif ext == ".docx":
        with zipfile.ZipFile(p) as z:
            parts = [n for n in z.namelist() if re.match(r"word/(document|header\d*|footer\d*)\.xml$", n)]
            txt = "\n\n".join(_xml_text(z.read(n).decode("utf-8", "replace"), ["w:p", "w:br", "w:tr"]) for n in sorted(parts))
    elif ext == ".pptx":
        with zipfile.ZipFile(p) as z:
            slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                            key=lambda n: int(re.findall(r"\d+", n)[-1]))
            txt = "\n\n".join(f"--- slide {i + 1} ---\n" + _xml_text(z.read(n).decode("utf-8", "replace"), ["a:p", "a:br"])
                              for i, n in enumerate(slides))
    elif ext == ".xlsx":
        with zipfile.ZipFile(p) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                sx = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
                shared = [html.unescape(re.sub(r"<[^>]+>", "", s)) for s in re.findall(r"<si>(.*?)</si>", sx, re.S)]
            rows = []
            for n in sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
                rows.append(f"--- {n.rsplit('/', 1)[-1]} ---")
                sx = z.read(n).decode("utf-8", "replace")
                for row in re.findall(r"<row\b[^>]*>(.*?)</row>", sx, re.S)[:400]:
                    cells = []
                    for attrs, val in re.findall(r"<c\b([^>]*)>(?:.*?<v>(.*?)</v>)?", row, re.S):
                        if 't="s"' in attrs and val.isdigit() and int(val) < len(shared):
                            cells.append(shared[int(val)])
                        else:
                            cells.append(html.unescape(val or ""))
                    rows.append("\t".join(cells))
            txt = "\n".join(rows)
    elif ext == ".pdf":
        return {"path": str(path), "note": "PDF: use the Read tool on this path (it reads PDFs page by page)."}
    else:
        raise SystemExit(f"unsupported type: {ext}")
    truncated = len(txt) > max_chars
    return {"path": str(path), "chars": len(txt), "truncated": truncated, "text": txt[:max_chars]}


# ---------------------------------------------------------------------- clean-up
def moved_path(rel, dirs):
    """Where a file of an outside docs folder ends up after `move` (docs/x -> .claude/docs/source/x)."""
    top, _, rest = rel.partition("/")
    return f".claude/docs/source/{rest}" if top == "docs" and len(dirs) == 1 else f".claude/docs/source/{rel}"


def cleanup(root, mode, dirs, state, dry_run=True):
    """mode=move: <dir>/ -> .claude/docs/source/<dir>/ ; mode=delete: back up then remove. Never touches git repos."""
    root = Path(root)
    if (root / ".git").exists():
        raise SystemExit("refused: the root is a git repository; docs inside a repository are never removed")
    ts = iso().replace(":", "").replace("-", "")[:15]
    backup = root / BACKUP_DIR / f"docs-{ts}"
    actions = []
    for d in dirs:
        src = root / d
        if not src.is_dir() or src.is_symlink():
            continue
        if any((src / x).exists() for x in (".git",)):
            continue
        files = [p for p in src.rglob("*") if p.is_file()]
        dest = root / (".claude/docs/source" if d == "docs" and len(dirs) == 1 else f".claude/docs/source/{d}")
        actions.append({"dir": d, "files": len(files), "mode": mode,
                        "to": _rel(dest, root) if mode == "move" else None, "backup": _rel(backup / d, root)})
        if dry_run:
            continue
        shutil.copytree(src, backup / d, dirs_exist_ok=True)
        if mode == "move":
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dest, dirs_exist_ok=True)
        shutil.rmtree(src)
        for tracked in [k for k in state.get("files", {}) if k.startswith(d + "/")]:
            state["files"].pop(tracked, None)  # keel-generated files that lived there are gone with the folder
    if not dry_run and actions:
        write_json(backup / "manifest.json", {"kind": "docs_cleanup", "mode": mode, "created": iso(), "actions": actions})
    return {"dry_run": dry_run, "actions": actions}
