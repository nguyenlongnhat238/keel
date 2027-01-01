"""Bringing generated content together with what is already in a file: JSON, marked blocks, three-way text merges."""
import copy
import difflib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


MD_BLOCK = ("<!-- keel:start -->", "<!-- keel:end -->")


# ======================================================================= merging
def json_merge(existing, ours):
    """Additive merge. Returns (merged, contributions, scalar_conflicts)."""
    merged = copy.deepcopy(existing)
    contrib, conflicts = [], []

    def walk(dst, src, path):
        for k, v in src.items():
            p = path + [k]
            if k not in dst and isinstance(v, dict):
                dst[k] = {}  # record leaves, not whole subtrees, so they can be withdrawn precisely
            elif k not in dst and isinstance(v, list):
                dst[k] = []
            if k not in dst:
                dst[k] = copy.deepcopy(v)
                contrib.append({"op": "set", "path": p, "value": v})
            elif isinstance(dst[k], dict) and isinstance(v, dict):
                walk(dst[k], v, p)
            elif isinstance(dst[k], list) and isinstance(v, list):
                for item in v:
                    if item not in dst[k]:
                        dst[k].append(copy.deepcopy(item))
                        contrib.append({"op": "append", "path": p, "value": item})
            elif dst[k] != v:
                conflicts.append({"path": p, "existing": dst[k], "ours": v})

    walk(merged, ours, [])
    return merged, contrib, conflicts
HOOK_SCRIPT = re.compile(r"[\w.-]+\.(?:py|sh|js)\b")


def json_left_out(base, existing, ours):
    """Parts of `ours` (as contributions) that keel had written before (`base`) and that are gone from the file: the user
    removed, moved or changed them, so a merge must not bring them back. What `base` does not have is new and is added."""
    out = []

    def scripts(entries):
        return {s for e in entries for s in HOOK_SCRIPT.findall(json.dumps(e)) if isinstance(e, dict)} - {"run.sh"}  # starts all of them

    def walk(b, e, o, path):
        for k, v in o.items():
            p = path + [k]
            if k not in b:
                continue
            if isinstance(v, dict):
                if k not in e:  # all of it, also a key that is new: a part of a removed server is of no use
                    out.extend(dict(c, path=p + c["path"]) for c in json_merge({}, v)[1])
                elif isinstance(b[k], dict) and isinstance(e[k], dict):
                    walk(b[k], e[k], v, p)
            elif isinstance(v, list):
                was, have = b[k] if isinstance(b[k], list) else [], e.get(k, [])
                if not isinstance(have, list):
                    continue
                # a hook that a new version writes differently is not new: its script tells
                gone = scripts(was) - scripts(have) if path[:1] == ["hooks"] else set()
                out.extend({"op": "append", "path": p, "value": x} for x in v
                           if x not in have and (x in was or scripts([x]) & gone))
            elif k not in e:
                out.append({"op": "set", "path": p, "value": v})

    walk(base, existing, ours, [])
    return out


def json_from(contribs):
    """The JSON that these contributions make up."""
    data = {}
    for c in contribs:
        cur = data
        for k in c["path"][:-1]:
            cur = cur.setdefault(k, {}) if isinstance(cur, dict) else {}
        if not isinstance(cur, dict):
            continue
        if c["op"] == "append":
            cur.setdefault(c["path"][-1], []).append(c["value"])
        else:
            cur[c["path"][-1]] = copy.deepcopy(c["value"])
    return data


def json_unmerge(data, contribs):
    data = copy.deepcopy(data)

    def parent(path):
        cur = data
        for k in path[:-1]:
            if not isinstance(cur, dict) or k not in cur:
                return None
            cur = cur[k]
        return cur

    for c in reversed(contribs):
        par = parent(c["path"])
        if par is None or not isinstance(par, dict):
            continue
        key = c["path"][-1]
        if c["op"] == "append" and isinstance(par.get(key), list):
            if c["value"] in par[key]:
                par[key].remove(c["value"])
            if not par[key]:
                par.pop(key, None)
        elif c["op"] in ("set", "override") and key in par:
            if c["op"] == "override":
                par[key] = c.get("previous")
            elif par[key] == c["value"]:
                par.pop(key)
    # prune empty dicts
    def prune(d):
        for k in list(d.keys()):
            if isinstance(d[k], dict):
                prune(d[k])
                if not d[k]:
                    d.pop(k)
    prune(data)
    return data


def block_apply(text, lines, markers):
    start, end = markers
    body = start + "\n" + "\n".join(lines) + "\n" + end + "\n"
    text = text or ""
    pat = re.compile(re.escape(start) + r".*?" + re.escape(end) + r"\n?", re.S)
    if pat.search(text):
        return pat.sub(lambda m: body, text, count=1)
    sep = "" if not text or text.endswith("\n") else "\n"
    return text + sep + ("\n" if text.strip() else "") + body


def block_remove(text, markers):
    start, end = markers
    pat = re.compile(r"\n?" + re.escape(start) + r".*?" + re.escape(end) + r"\n?", re.S)
    return pat.sub("\n", text or "").strip("\n") + ("\n" if (text or "").strip() else "")


def three_way(current, base, new):
    if not shutil.which("git"):
        return None, False
    with tempfile.TemporaryDirectory() as td:
        paths = []
        for name, txt in (("cur", current), ("base", base), ("new", new)):
            p = Path(td) / name
            p.write_text(txt, encoding="utf-8")
            paths.append(str(p))
        r = subprocess.run(["git", "merge-file", "-p", "-L", "yours", "-L", "base", "-L", "keel", *paths],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=td)
        if not 0 <= r.returncode <= 127:  # that many conflicts; above it, git itself failed
            return None, False
        return r.stdout, r.returncode == 0


def _rename_content(content, old, new):
    return re.sub(rf"^name:\s*{re.escape(old)}\s*$", f"name: {new}", content, count=1, flags=re.M)


def _rename_dest(dest):
    p = Path(dest)
    if p.name == "SKILL.md":
        skill = p.parent.name
        return str(p.parent.parent / f"pk-{skill}" / "SKILL.md"), skill, f"pk-{skill}"
    return str(p.parent / f"pk-{p.name}"), p.stem, f"pk-{p.stem}"


# ======================================================================= plan
def _diff(old, new, dest):
    return "".join(difflib.unified_diff((old or "").splitlines(True), (new or "").splitlines(True),
                                        fromfile=f"a/{dest}", tofile=f"b/{dest}"))


def _still_wanted(contrib, wanted):
    """Is a previous contribution still part of what we generate now?"""
    for w in wanted:
        if w["op"] == "set":
            # a 'set' of a parent dict covers every nested value below it
            if contrib["path"][:len(w["path"])] == w["path"]:
                cur = w["value"]
                ok = True
                for k in contrib["path"][len(w["path"]):]:
                    if isinstance(cur, dict) and k in cur:
                        cur = cur[k]
                    else:
                        ok = False
                        break
                if ok and (cur == contrib["value"] or (isinstance(cur, list) and contrib["value"] in cur)):
                    return True
        elif w["path"] == contrib["path"] and w["value"] == contrib["value"]:
            return True
    return False


def _ours_previously(prev, conflict):
    return any(p.get("path") == conflict["path"] for p in prev if p.get("op") in ("set", "override"))


def _set_path(d, path, value):
    cur = d
    for k in path[:-1]:
        cur = cur.setdefault(k, {})
    cur[path[-1]] = value
