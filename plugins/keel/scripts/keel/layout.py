"""Files keel wrote earlier and does not write any more: which of them a plan may take away."""
import os
from pathlib import Path

from .util import sha256_file


def _skill_folder(rel):
    """.claude/skills/tdd/x/y.md -> .claude/skills/tdd: a skill goes or stays as a whole."""
    parts = Path(rel).parts
    return "/".join(parts[:3]) if parts[:2] == (".claude", "skills") and len(parts) > 3 else rel


def retired(root, state, dests):
    """{"remove": {path: sha}, "kept": [{path, reason}]} for copied third-party skills that are no longer chosen.

    Only files keel tracks and nobody changed; with anything of the user's in a skill folder, that whole skill stays."""
    root, groups = Path(root), {}
    for rel, rec in state["files"].items():
        if rec.get("section") == "vendor" and rec.get("mode") in ("file", "copy") and rel not in dests and (root / rel).is_file():
            groups.setdefault(_skill_folder(rel), []).append(rel)
    out = {"remove": {}, "kept": []}
    notices = groups.pop(".claude/THIRD-PARTY-NOTICES.md", [])
    for folder, files in sorted(groups.items()):
        there = {Path(os.path.relpath(p, root)).as_posix() for p in (root / folder).rglob("*") if not p.is_dir()} if (root / folder).is_dir() else set(files)
        if there - set(files):
            reason = "has files of yours"
        elif any(state["files"][f].get("kept") or sha256_file(root / f) != state["files"][f].get("sha256") for f in files):
            reason = "you changed it"
        else:
            out["remove"].update({f: sha256_file(root / f) for f in sorted(files)})
            continue
        out["kept"].append({"path": folder, "reason": reason})
    if not out["kept"]:  # the licence notices stay as long as a copied skill does
        out["remove"].update({f: sha256_file(root / f) for f in notices if sha256_file(root / f) == state["files"][f].get("sha256")})
    return out
