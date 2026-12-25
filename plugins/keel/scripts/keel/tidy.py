"""Tidy an existing .claude/ after setup: history files go into the database, integrated documents leave.

Rules that keep this safe:
- only plain files inside <root>/.claude are ever removed, and only what the plan listed (content hash must still match);
- history is removed only after its import was read back from the database;
- a document is removed only when Claude declared where its content went (answers `tidy.docs`) and that file exists;
- everything removed is first copied to .claude/.backup/<ts>/ (undo: setup-reset --restore <ts>);
- without asking (`--auto`), files are removed only if a byte-identical copy is in a pre-setup backup folder
  (.claude.bk-*) and git does not track them. Importing never needs a question: it deletes nothing.
"""
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

from .docsrc import HISTORY_DIRS, claude_docs, history_files
from .legacy import BACKUP_RE, NOT_BACKUP
from .util import BACKUP_DIR, TEMPLATES, iso, read_text, sha256_file, ts_compact, write_json

SOURCE_DIR = ".claude/docs/source"
TEXT_HISTORY = {".md", ".markdown", ".txt"}
FACT_RES = [re.compile(r"https?://[^\s)>\]\"'`|]+"), re.compile(r"`([^`\n]{4,80})`")]


def _memdb():
    spec = importlib.util.spec_from_file_location("keel_memdb", TEMPLATES / "memdb/keel_memdb.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rel(p, root):
    return Path(os.path.relpath(p, root)).as_posix()


def parse_map(text):
    """`old -> new[, new2]` lines (bullets and backticks allowed) -> {old: [new, ...]}"""
    out = {}
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*(?:[-*]\s+)?`?(.+?)`?\s*(?:->|→|=>)\s*(.+?)\s*$", line)
        if m:
            out[m.group(1).strip()] = [x.strip(" `") for x in m.group(2).split(",") if x.strip(" `")]
    return out


def move_target(path):
    """.claude/docs/x.pdf or .claude/notes/x.pdf -> .claude/docs/source/{x.pdf,notes/x.pdf}"""
    sub = path[len(".claude/"):]
    return f"{SOURCE_DIR}/{sub[len('docs/'):] if sub.startswith('docs/') else sub}"


def _backup_hashes(root):
    """Hashes of every file in the root's `.claude.bk-*` style folders."""
    out = set()
    for e in Path(root).iterdir():
        if e.is_dir() and not e.is_symlink() and BACKUP_RE.match(e.name) and e.name not in NOT_BACKUP:
            out |= {sha256_file(p) for p in e.rglob("*") if p.is_file()}
    return out


def _git_tracked(root):
    if not shutil.which("git"):
        return set()
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", ".claude"], capture_output=True, text=True, timeout=20)
        return set(filter(None, r.stdout.split("\0"))) if r.returncode == 0 else set()
    except (OSError, subprocess.SubprocessError):
        return set()


def _history(root, scan, ctx):
    """(items, kept) for database mode: the current .claude/ first, then the old setups the user chose to inherit."""
    root, items, kept = Path(root), [], []
    if not ctx["workflow"]["db"]:
        return items, kept
    bases = [(root / ".claude", True)]
    if "workdata" in ctx["legacy"]["carry"]:
        for s in (scan.get("legacy") or {}).get("sources", []):
            if s.get("carry"):
                b = root / s["path"]
                bases.append((b / ".claude" if (b / ".claude").is_dir() and b.name != ".claude" else b, False))
    db, seen = _memdb(), set()
    done = db.Store(root)
    imported = done.imported_shas()  # an old setup stays on disk after its import: do not offer it again
    if done.c:
        done.c.close()
    for base, own in bases:
        for p, kind in history_files(base):
            sha, rel = sha256_file(p), _rel(p, root)
            if not own and (sha in seen or sha in imported):
                continue
            seen.add(sha)
            if p.suffix.lower() not in TEXT_HISTORY:
                if own:
                    kept.append({"path": rel, "reason": "not a text file"})
                continue
            text = read_text(p)
            if text is None:
                kept.append({"path": rel, "reason": "not valid UTF-8"})
                continue
            items.append({"path": rel, "kind": kind, "sha": sha, "entries": len(db.file_entries(kind, p.name, text)), "remove": own})
    return items, kept


def lost_facts(text, everything):
    """Links and `code` of an old document that appear in none of the new files (a cheap check on the integration)."""
    found = []
    for rx in FACT_RES:
        for hit in rx.findall(text or ""):
            hit = hit.rstrip(".,;:")
            if hit not in everything and hit not in found:
                found.append(hit)
    return found


def doc_map(ctx):
    return {} if ctx["docs"]["mode"] in ("index", "skip") and ctx["scan"].get("docs_found") else parse_map(ctx["a"].get("tidy", {}).get("docs"))


def preview(root, scan, ctx, outs, state):
    """Computed by `plan`; stored in changes.json and, after apply, in state.json as the only thing `run` may act on."""
    root = Path(root)
    items, kept = _history(root, scan, ctx)
    dests = {o["dest"] for o in outs}
    candidates = {d["path"]: d for d in claude_docs(root)}
    mapping, docs, replaced, problems = doc_map(ctx), [], [], []
    everything = "\n".join(str(o.get("content") or o.get("json") or "") for o in outs)
    for path, into in mapping.items():
        if path not in candidates:
            if path in (state.get("tidied") or {}) or path in state["files"]:
                continue  # done in an earlier run
            problems.append({"path": path, "problem": "not a user document inside .claude/ (nothing will be removed)"})
            continue
        move = [d for d in into if d.rstrip("/") == SOURCE_DIR or d.startswith(SOURCE_DIR + "/")]
        bad = [d for d in into if d not in dests and d not in move]
        if bad or not into:
            problems.append({"path": path, "problem": f"target {', '.join(bad) or '(none)'} is not a file this setup writes; the document stays"})
            continue
        entry = {"path": path, "into": into, "sha": sha256_file(root / path)}
        if move:
            entry["move_to"] = move_target(path)
        else:
            lost = lost_facts(read_text(root / path), everything)
            if lost:
                entry["not_carried_over"] = lost[:15]
                entry["not_carried_over_count"] = len(lost)
        if path in dests and not move:  # the new file has the same name: `apply` replaces it (after a backup)
            replaced.append(entry)
        else:
            docs.append(entry)
    removing = [i for i in items if i["remove"]] + docs
    reasons = []
    if removing or replaced:
        copies, tracked = _backup_hashes(root), _git_tracked(root)
        no_copy = [x["path"] for x in removing if x["sha"] not in copies]
        in_git = [x["path"] for x in removing if x["path"] in tracked]
        if no_copy:
            reasons.append({"reason": "no copy in a pre-setup backup (.claude.bk-*)", "files": no_copy})
        if in_git:
            reasons.append({"reason": "tracked by git: teammates would lose these files", "files": in_git})
    return {"history": items, "docs": docs, "replaced": replaced, "kept": kept, "problems": problems,
            "not_integrated": [p for p in candidates if p not in {x["path"] for x in docs + replaced}],
            "needed": bool(items or docs), "auto": not reasons, "ask_because": reasons}


def compact(pv):
    """The same preview, short enough to print."""
    by_kind = {}
    for i in pv["history"]:
        k = by_kind.setdefault(i["kind"], {"files": 0, "entries": 0})
        k["files"] += 1
        k["entries"] += i["entries"]
    out = {k: pv[k] for k in ("auto", "ask_because", "kept", "problems", "not_integrated")}
    out["ask_because"] = [{"reason": r["reason"], "count": len(r["files"]), "files": r["files"][:10]} for r in pv["ask_because"]]
    out["history"] = {"to": ".claude/data/history.db", "by_kind": by_kind,
                      "remove_files": sum(1 for i in pv["history"] if i["remove"])} if pv["history"] else None
    out["docs"] = [{k: v for k, v in d.items() if k != "sha"} for d in pv["docs"]]
    out["replaced"] = [{k: v for k, v in d.items() if k != "sha"} for d in pv["replaced"]]
    return out


def run(root, state, mode="dry"):
    """mode: dry | auto (import always; remove only when `auto` still holds) | yes (the user confirmed the removal)."""
    root = Path(root).resolve()
    pv = state.get("tidy") or {}
    items, docs = pv.get("history", []), pv.get("docs", [])
    if not items and not docs:
        return {"nothing_to_do": True}
    removing = [i for i in items if i["remove"]] + docs
    if mode == "dry":
        return dict(compact(pv), dry_run=True)
    copies, tracked = (_backup_hashes(root), _git_tracked(root)) if mode == "auto" else (set(), set())
    res = {"imported": {"files": 0, "entries": 0, "already_there": 0, "redacted_files": []}, "removed": [], "moved": [], "kept": list(pv.get("kept", []))}
    failed = set()

    def keep(path, reason):
        failed.add(path)
        res["kept"].append({"path": path, "reason": reason})

    if items:
        store = _memdb().Store(root, create=True)
        for i in items:
            p = root / i["path"]
            if not p.is_file() or sha256_file(p) != i["sha"]:
                keep(i["path"], "changed or gone since the plan")
                continue
            try:
                r = store.import_file(i["kind"], i["path"], p.read_bytes())
            except (ValueError, OSError) as e:
                keep(i["path"], f"not imported: {e}")
                continue
            res["imported"]["files"] += 1
            res["imported"]["entries"] += r["added"]
            res["imported"]["already_there"] += r["entries"] - r["added"]
            if r["redacted"]:
                res["imported"]["redacted_files"].append(i["path"])
        store.c.close()

    todo = []
    for x in removing:
        p = root / x["path"]
        if x["path"] in failed:
            continue
        if not x["path"].startswith(".claude/") or p.is_symlink() or not str(p.resolve()).startswith(str(root / ".claude") + os.sep):
            keep(x["path"], "outside .claude/")
        elif not p.is_file() or sha256_file(p) != x["sha"]:
            keep(x["path"], "changed or gone since the plan")
        elif not x.get("move_to") and any(not (root / d).is_file() for d in x.get("into", [])):
            keep(x["path"], "the file its content should have gone to was not written")
        elif x.get("move_to") and (root / x["move_to"]).exists():
            keep(x["path"], f"{x['move_to']} already exists")
        elif mode == "auto" and x["sha"] not in copies:
            keep(x["path"], "no copy in a pre-setup backup: confirm first")
        elif mode == "auto" and x["path"] in tracked:
            keep(x["path"], "tracked by git: confirm first")
        else:
            todo.append(x)
    res["needs_confirmation"] = any(k["reason"].endswith("confirm first") for k in res["kept"])
    if todo:
        ts = ts_compact()
        bdir = root / BACKUP_DIR / ts
        n = 1
        while bdir.exists():
            bdir, n = root / BACKUP_DIR / f"{ts}-{n}", n + 1
        saved = [x["path"] for x in todo] + [".claude/setup/state.json"]
        for rel in saved:
            if (root / rel).is_file():
                dst = bdir / "files" / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / rel, dst)
        write_json(bdir / "manifest.json", {"kind": "tidy", "ts": bdir.name, "created": [x["move_to"] for x in todo if x.get("move_to")],
                                            "removed": [x["path"] for x in todo]})
        dirs = set()
        for x in todo:
            p = root / x["path"]
            if sha256_file(bdir / "files" / x["path"]) != x["sha"]:
                keep(x["path"], "backup copy could not be verified")
                continue
            if x.get("move_to"):
                (root / x["move_to"]).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, root / x["move_to"])
                res["moved"].append({"from": x["path"], "to": x["move_to"]})
            else:
                res["removed"].append(x["path"])
            p.unlink()
            state.setdefault("tidied", {})[x["path"]] = x["sha"]
            state["files"].pop(x["path"], None)
            dirs.add(p.parent)
        res["removed_dirs"] = _prune(root, dirs, state)
        res["backup"] = _rel(bdir, root)
        state["backups"].append({"ts": bdir.name, "kind": "tidy", "at": iso()})
    left = {k["path"] for k in res["kept"] if k["reason"].endswith("confirm first")}
    state["tidy"] = dict(pv, history=[i for i in items if i["path"] in left], docs=[d for d in docs if d["path"] in left]) if left else {}
    return res


def _prune(root, dirs, state):
    """Remove the folders that became empty (a lone .gitkeep of keel counts as empty), never .claude itself."""
    gone = []
    todo = sorted(dirs, key=lambda d: -len(d.parts))
    while todo:
        d = todo.pop(0)
        if d == root / ".claude" or root / ".claude" not in d.parents or not d.is_dir():
            continue
        left = list(d.iterdir())
        if [p.name for p in left] == [".gitkeep"] and d.name.lower() in HISTORY_DIRS:
            left[0].unlink()
            state["files"].pop(_rel(left[0], root), None)
            left = []
        if not left:
            d.rmdir()
            gone.append(_rel(d, root))
            todo.append(d.parent)
    return gone
