"""Taking the setup out again, and going back to a backup."""
import json
import re
import shutil
from pathlib import Path

from .applying import _is_workdata
from .generate import IGN_BLOCK
from .merge import MD_BLOCK, json_unmerge, block_remove
from .state import OLD_SETUP_DIR, load_state, setup_dir
from .util import (BACKUP_DIR, SETUP_DIR, WORKDATA, read_json, read_text, rel_path, sha256_file, new_backup, ts_compact,
                   write_json, write_text)

HEADER_RE = re.compile(r"generated-by: keel")


def reset_plan(root, include_workdata=False):
    root = Path(root)
    st = load_state(root)
    delete, unmerge, keep = [], [], []
    for dest, rec in st["files"].items():
        p = root / dest
        if not p.exists():
            continue
        if rec.get("workdata") or _is_workdata(dest):
            (delete if include_workdata else keep).append(dest)
            continue
        if rec.get("mode") in ("json_merge", "block", "block_md"):
            unmerge.append({"dest": dest, "mode": rec["mode"], "created": rec.get("created", False)})
        else:
            state_note = "modified" if sha256_file(p) != rec.get("sha256") else "ok"
            delete.append(dest if state_note == "ok" else dest + "  [modified by user]")
    # stray files carrying our header but not in state
    cdir = root / ".claude"
    if cdir.is_dir():
        for p in cdir.rglob("*"):
            rel = rel_path(p, root)
            if not p.is_file() or rel.startswith((BACKUP_DIR, SETUP_DIR + "/", OLD_SETUP_DIR + "/")) or rel in st["files"]:
                continue
            if _is_workdata(rel):
                continue
            head = (read_text(p) or "")[:400]
            if HEADER_RE.search(head):
                delete.append(rel)
    if include_workdata:
        for w in WORKDATA:
            p = root / w
            if p.is_dir():
                delete += [rel_path(x, root) for x in p.rglob("*") if x.is_file()]
            elif p.is_file():
                delete.append(w)
    else:
        for w in WORKDATA:
            if (root / w).exists() and w not in keep:
                keep.append(w)
    delete = sorted(set(delete))
    setup_files = [rel_path(x, root) for x in setup_dir(root).rglob("*") if x.is_file()] if setup_dir(root).is_dir() else []
    return {"delete": delete, "unmerge": unmerge, "keep": sorted(set(keep)), "setup_state": setup_files,
            "git_config": st.get("git_config", []), "include_workdata": include_workdata}


def reset(root, include_workdata=False, dry_run=True):
    root = Path(root)
    rp = reset_plan(root, include_workdata)
    if dry_run:
        rp["dry_run"] = True
        return rp
    st = load_state(root)
    ts = new_backup(root)
    bdir = root / BACKUP_DIR / ts
    files = [d.split("  [")[0] for d in rp["delete"]] + [u["dest"] for u in rp["unmerge"]] + rp["setup_state"]
    for dest in files:
        src = root / dest
        if src.is_file():
            dst = bdir / "files" / dest
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for dest in [d.split("  [")[0] for d in rp["delete"]]:
        try:
            (root / dest).unlink()
        except FileNotFoundError:
            pass
        parent = (root / dest).parent
        while parent != root and not str(parent).startswith(str(root / ".claude")) and parent.is_dir() \
                and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    for u in rp["unmerge"]:
        p = root / u["dest"]
        contrib = st["contributions"].get(u["dest"])
        if u["mode"] == "json_merge":
            try:
                data = json.loads(read_text(p) or "{}")
            except ValueError:
                continue
            data = json_unmerge(data, contrib or [])
            if u["created"] and (not data or set(data) <= {"$schema"}):
                p.unlink()
            else:
                write_text(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        else:
            markers = (contrib or {}).get("block") or (MD_BLOCK if u["mode"] == "block_md" else IGN_BLOCK)
            text = block_remove(read_text(p), markers)
            if u["created"] and not text.strip():
                p.unlink()
            else:
                write_text(p, text)
    if setup_dir(root).is_dir():
        shutil.rmtree(setup_dir(root))
    _prune_empty(root / ".claude", root / BACKUP_DIR)
    write_json(bdir / "manifest.json", {"kind": "reset", "ts": ts, "deleted": rp["delete"],
                                        "unmerged": [u["dest"] for u in rp["unmerge"]],
                                        "include_workdata": include_workdata})
    rp.update({"dry_run": False, "backup": rel_path(bdir, root),
               "restore_hint": f"/keel:setup-reset --restore {ts}"})
    return rp


def _prune_empty(d, backup_dir):
    """Remove empty directories under d (never the backup tree)."""
    if not d.is_dir():
        return
    for p in sorted(d.rglob("*"), key=lambda x: -len(x.parts)):
        if not p.is_dir() or p == backup_dir or backup_dir in p.parents:
            continue
        if not any(p.iterdir()):
            p.rmdir()


def list_backups(root):
    b = Path(root) / BACKUP_DIR
    if not b.is_dir():
        return []
    out = []
    for d in sorted(b.iterdir()):
        if d.name == "history":  # earlier versions of entries changed by memory_update
            continue
        m = read_json(d / "manifest.json", {}) or {}
        out.append({"ts": d.name, "kind": m.get("kind"), "files": sum(1 for x in (d / "files").rglob("*") if x.is_file()) if (d / "files").is_dir() else 0})
    return out


def restore(root, ts, dry_run=True):
    root = Path(root)
    bdir = root / BACKUP_DIR / ts
    m = read_json(bdir / "manifest.json")
    if not m:
        raise SystemExit(f"backup {ts} not found; available: {[b['ts'] for b in list_backups(root)]}")
    files = [rel_path(p, bdir / "files") for p in (bdir / "files").rglob("*") if p.is_file()] if (bdir / "files").is_dir() else []
    to_delete = m.get("created", []) if m.get("kind") in ("apply", "tidy", "skills") else []
    new_setup = root / SETUP_DIR
    if f"{OLD_SETUP_DIR}/state.json" in files and new_setup.is_dir():
        at = load_state(root).get("layout_moved")
        if at and ts[:1].isdigit() and ts < at and m.get("kind") != "reset":
            raise SystemExit(f"backup {ts} is from before keel moved its files to .claude/keel/ and holds only a part of them; "
                             f"restore {at} first, then this one")
        to_delete = sorted(set(to_delete) | {rel_path(p, root) for p in new_setup.rglob("*") if p.is_file()})
    res = {"ts": ts, "kind": m.get("kind"), "restore": sorted(files), "delete_created": to_delete, "dry_run": dry_run}
    if dry_run:
        return res
    pre = root / BACKUP_DIR / (ts_compact() + "_pre-restore")
    for rel in files + to_delete:
        src = root / rel
        if src.is_file():
            dst = pre / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    write_json(pre / "manifest.json", {"kind": "pre-restore", "ts": pre.name, "of": ts})
    for rel in files:
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bdir / "files" / rel, dst)
    for rel in to_delete:
        if rel not in files and (root / rel).is_file():
            (root / rel).unlink()
    _prune_empty(root / ".claude/keel", root / BACKUP_DIR)
    if (root / ".claude/keel").is_dir() and not any((root / ".claude/keel").iterdir()):
        (root / ".claude/keel").rmdir()
    res["pre_restore_backup"] = rel_path(pre, root)
    return res
