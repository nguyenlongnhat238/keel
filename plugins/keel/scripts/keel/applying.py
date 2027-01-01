"""Writing a reviewed plan into the project, with a backup first."""
import os
import shutil
from pathlib import Path

from . import layout, tidy
from .state import load_state, save_state, setup_dir
from .util import (BACKUP_DIR, SETUP_DIR, WORKDATA, iso, plugin_version, read_json, read_text, rel_path, sha256_file, new_backup,
                   write_json)


# ======================================================================= reset / restore
def _is_workdata(dest):
    return any(dest == w or dest.startswith(w + "/") for w in WORKDATA)


# ======================================================================= apply
def apply(root, staging, decisions):
    root = Path(root)
    staging = Path(staging)
    plan_data = read_json(staging / "changes.json")
    if not plan_data:
        raise SystemExit("no changes.json in staging; run plan first")
    stale = [c["dest"] for c in plan_data["changes"]
             if c["action"] not in ("error",) and sha256_file(root / c.get("moved_from", c["dest"])) != c["pre_sha"]]
    going = (plan_data.get("retired") or {}).get("remove") or {}
    stale += [rel for rel, sha in going.items() if sha256_file(root / rel) != sha]
    if stale:
        return {"ok": False, "error": "files changed since plan; run plan again", "stale": stale}
    for c in plan_data["changes"]:  # before anything is written
        if c["action"] == "conflict" and (decisions.get(c["dest"]) or c["default_decision"]) == "merge" \
                and "<<<<<<< " in (read_text(staging / "merged" / c["dest"]) or ""):
            return {"ok": False, "error": f"unresolved conflict markers in {staging / 'merged' / c['dest']}; edit it or choose keep/new"}
    mv = plan_data.get("moves") or {}
    moved = mv.get("files") or {}
    st = load_state(root)
    ts = new_backup(root)
    bdir = root / BACKUP_DIR / ts
    created, modified, skipped, renamed = [], [], [], []

    def backup(dest):
        src = root / dest
        if src.is_file():
            dst = bdir / "files" / dest
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    for sf in ("answers.json", "state.json"):
        p = setup_dir(root) / sf
        if p.is_file():
            backup(rel_path(p, root))
    if moved or setup_dir(root) != root / SETUP_DIR:
        created += layout.copy_to_new_places(root, st, moved, backup)
        st["layout_moved"] = ts
    here = set(created)

    for c in plan_data["changes"]:
        dest, action = c["dest"], c["action"]
        decision = decisions.get(dest) or c.get("default_decision")
        staged = staging / "files" / dest
        target = root / dest
        write_from = None
        final_dest = dest
        if action in ("unchanged", "skip", "error"):
            if action == "unchanged" and c.get("generated") is not None:
                st["generated"][dest] = c["generated"]
            if action == "unchanged" and c["mode"] in ("file", "copy"):
                tracked = st["files"].get(dest, {})
                if not tracked:
                    st["files"][dest] = _file_record(c, root / dest, tracked)
            continue
        if action == "adopt":
            st["files"][dest] = _file_record(c, target, {})
            _save_base(root, staging, dest)
            continue
        if action in ("create", "update", "merge"):
            write_from = staged
        elif action == "conflict":
            if decision == "new":
                write_from = staged
            elif decision == "merge":
                merged = staging / "merged" / dest
                write_from = merged
            else:  # keep: remember that the user's version is intentional
                rec = st["files"].get(dest, {})
                rec.update({"sha256": sha256_file(target), "generated_sha": c["generated_sha"],
                            "template_version": plugin_version(), "kept": True})
                st["files"][dest] = rec
                _save_base(root, staging, dest)
                skipped.append(dest)
                continue
        elif action == "name_conflict":
            if decision == "skip":
                skipped.append(dest)
                continue
            if decision == "rename":
                final_dest = c["rename_to"]
                write_from = staging / "renamed" / final_dest
                renamed.append({"from": dest, "to": final_dest})
            else:
                write_from = staged
        elif action == "foreign":
            if decision != "replace":
                skipped.append(dest)
                continue
            write_from = staged
        elif action == "conflict_json":
            write_from = (staging / "override" / dest) if decision == "new" else staged
            if decision == "new":
                prev = st["contributions"].get(dest, [])
                for sc in c.get("scalar_conflicts", []):
                    c.setdefault("contributions", prev).append(
                        {"op": "override", "path": sc["path"], "value": sc["ours"], "previous": sc["existing"]})
        target = root / final_dest
        existed = target.exists()
        if final_dest in here:  # moved a moment ago: its old version is in the backup under its old name
            pass
        elif existed:
            backup(final_dest)
            modified.append(final_dest)
        else:
            created.append(final_dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(write_from, target)
        if c.get("exec"):
            os.chmod(target, 0o755)
        if c["mode"] in ("file", "copy"):
            rec = _file_record(c, target, st["files"].get(final_dest, {}))
            if final_dest != dest:
                rec["generated_sha"] = sha256_file(target)
                rec["renamed_from"] = dest
            st["files"][final_dest] = rec
            if final_dest == dest:
                _save_base(root, staging, dest)
        elif c["mode"] in ("json_merge", "block", "block_md"):
            st["files"][dest] = {"mode": c["mode"], "sha256": sha256_file(target), "section": c["section"],
                                 "phase": c["phase"], "keys": c.get("keys", []), "created": not existed or
                                 st["files"].get(dest, {}).get("created", False), "template_version": plugin_version()}
            if c.get("generated") is not None:
                st["generated"][dest] = c["generated"]
            if c.get("contributions") is not None:
                st["contributions"][dest] = c["contributions"]
            if c.get("block"):
                st["contributions"][dest] = {"block": c["block"]}
        elif c["mode"] == "once":
            st["files"][dest] = {"mode": "once", "workdata": True, "section": c["section"], "phase": c["phase"],
                                 "keys": c.get("keys", []), "created": True}
    for rel in going:
        backup(rel)
        (root / rel).unlink()
        st["files"].pop(rel, None)
        (setup_dir(root) / "base" / rel).unlink(missing_ok=True)
    dirs = {(root / rel).parent for rel in going}.union(*(layout.drop_pycache(root / rel) for rel in going))
    dirs |= layout.remove_old_places(root, moved)  # last: settings.json names the new places by now
    dirs |= layout.drop_forwarders(root)
    tidy.prune(root, {d for d in dirs if d.is_dir()}, st)
    git_hooks = layout.refresh_git_hooks((mv.get("git_hooks") or {}).get("refresh") or {})
    lost = [r for r in mv.get("references") or [] if r["now"] == "removed"]
    if lost:  # `validate` repeats them until fixed (it finds old names of moved files by itself)
        st["stale_references"] = (st.get("stale_references") or []) + lost[:50]
    write_json(bdir / "manifest.json", {"kind": "apply", "ts": ts, "created": created, "modified": modified, "removed": sorted(going)})
    st["template_version"] = plugin_version()
    st["keel_version"] = plugin_version()
    st["backups"].append({"ts": ts, "kind": "apply", "at": iso()})
    st["last_apply"] = iso()
    st["tidy"] = plan_data.get("tidy") or {}  # what `tidy` may touch: exactly what was reviewed
    save_state(root, st)
    return {"ok": True, "backup": rel_path(bdir, root), "created": created, "modified": modified,
            "skipped": skipped, "renamed": renamed, "removed": sorted(going), "moved": moved, "forwarders": [Path(f).name for f in layout.forwarders(moved)],
            "git_hooks_updated": git_hooks, "stale_references": mv.get("references") or [], "post_actions": plan_data.get("post_actions", [])}


def _file_record(c, target, prev):
    rec = dict(prev)
    rec.update({"mode": c["mode"], "sha256": sha256_file(target), "generated_sha": c.get("generated_sha"),
                "section": c["section"], "phase": c["phase"], "keys": c.get("keys", []),
                "template_version": plugin_version()})
    rec.pop("kept", None)
    return rec


def _save_base(root, staging, dest):
    src = Path(staging) / "base" / dest
    if src.is_file():
        dst = setup_dir(root) / "base" / dest
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
