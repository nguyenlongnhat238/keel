"""What keel depends on, which version is here, which is newest, and how to move to it. Network: only when asked.

keel itself, graphify (the optional code map), gitleaks (the user's own tool, only reported) and the skills imported
from marketplaces. The bundled third-party skills are pinned in keel and arrive with a keel release.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .state import load_state, setup_dir
from .util import TEMPLATES, plugin_version, read_json

GRAPHIFY_REPO = "Graphify-Labs/graphify"
MARK = {"update": "⬆", "current": "✓", "unknown": "?", "info": "•", "newer": "✓"}


def _module(rel, name):
    spec = importlib.util.spec_from_file_location(name, TEMPLATES / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str((TEMPLATES / rel).parent))  # the hook imports its library from its own folder
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.pop(0)
    return mod


def _try(f):
    """What changed is a bonus: the update is still offered when the notes cannot be read."""
    try:
        return f()
    except Exception:
        return []


def _status(ver, have, latest):
    if not ver(have) or not ver(latest):
        return "unknown"
    return "update" if ver(latest) > ver(have) else "current" if ver(latest) == ver(have) else "newer"


# ------------------------------------------------------------------------ keel
def _keel(root, net):
    mine = net.installed_keel(str(root))
    have = mine.get("version") or plugin_version()
    item = {"id": "keel", "name": "keel", "installed": have, "latest": net.latest_keel()}
    item["status"] = _status(net.ver, have, item["latest"])
    if item["status"] == "update":
        item["highlights"] = _try(lambda: net.changelog(net.get(net.RAW + "CHANGELOG.md"), net.ver(have)))
        if mine.get("scope") == "synced":
            item["note"] = ("this keel comes from the plugin directory: Claude Code downloads the new version by itself when it starts. "
                            "The directory can be some days behind")
            item["then"] = "start Claude Code again, /reload-plugins if it asks for it, then /keel:setup in each project"
        elif mine:
            market = mine["id"].split("@", 1)[1]
            item["commands"] = [f"claude plugin marketplace update {market}", f"claude plugin update {mine['id']} --scope {mine['scope']}"]
            item["then"] = "/reload-plugins, then /keel:setup in each project"
        else:
            item["note"] = "keel runs from a folder here, not as an installed plugin: update that folder"
    return item


def _project(root, net):
    setup = load_state(root).get("template_version")
    if not setup:
        return None
    have = net.installed_keel(str(root)).get("version") or plugin_version()
    item = {"id": "project", "name": "keel files in this project", "installed": setup, "latest": have, "status": _status(net.ver, setup, have)}
    if item["status"] == "update":
        item["then"] = "/keel:setup"
    elif item["status"] == "newer":
        item["note"] = "set up with a newer keel than yours: update keel first"
    return item


# -------------------------------------------------------------------- graphify
def _codemap():
    return _module("codemap/codemap.py", "keel_codemap")


def _installer(exe):
    """How the installed graphify got here: only an isolated tool install can be updated safely."""
    real = os.path.realpath(exe).replace("\\", "/")
    return "uv" if re.search(r"/uv/tools/|/graphifyy/bin/", real) and "/pipx/" not in real else "pipx" if "/pipx/" in real else None


def _extras(exe):
    """Extras chosen when graphify was installed with uv, e.g. [mcp]: a new install has to name them again."""
    receipt = Path(os.path.realpath(exe)).parent.parent / "uv-receipt.toml"
    try:
        m = re.search(r'name\s*=\s*"graphifyy"[^}]*?extras\s*=\s*\[([^\]]*)\]', receipt.read_text(encoding="utf-8"))
    except OSError:
        return ""
    names = re.findall(r'"([\w.-]+)"', m.group(1)) if m else []
    return f"[{','.join(names)}]" if names else ""


def _install_cmd(tool, version, extras=""):
    pkg = f"graphifyy{extras}=={version}"  # double y: other graphify* packages on PyPI are not related
    return ["uv", "tool", "install", pkg] if tool == "uv" else ["pipx", "install", "--force", pkg]


def _graphify_notes(net, have, latest):
    """Release titles and lines between two versions; security lines first, because they decide how soon to update."""
    out = []
    for r in json.loads(net.get(f"https://api.github.com/repos/{GRAPHIFY_REPO}/releases?per_page=40", 3000000)):
        v = str(r.get("tag_name") or "").lstrip("v")
        if not net.ver(v) or not net.ver(have) < net.ver(v) <= net.ver(latest):
            continue
        body = r.get("body") or ""
        security = re.search(r"(?ims)^#+\s*security\s*$(.*?)(?=^#+\s|\Z)", body)
        first = next((x for x in body.splitlines() if x.strip() and not x.startswith("#")), "")
        out.append({"version": v, "date": str(r.get("published_at") or "")[:10], "title": net.clean(first, 220),
                    "security": [net.clean(x, 220) for x in re.findall(r"(?m)^- (.+)$", security.group(1))][:4] if security else []})
    return out[:10]


def _graphify(root, net):
    if not (Path(root) / ".claude/keel/codemap/codemap.py").is_file():
        return None
    cm = _codemap()
    exe = cm.find_graphify()
    info = json.loads(net.get("https://pypi.org/pypi/graphifyy/json", 60000000))
    latest = str((info.get("info") or {}).get("version"))
    files = (info.get("releases") or {}).get(latest) or info.get("urls") or []
    item = {"id": "graphify", "name": "graphify (code map)", "installed": net.graphify_version(exe) if exe else None, "latest": latest,
            "released": str(files[0].get("upload_time") or "")[:10] if files else None, "tested": cm.TESTED_GRAPHIFY}
    item["status"] = _status(net.ver, item["installed"], latest) if exe else "info"
    if not exe:
        item["note"] = "not installed; /keel:setup offers it"
    elif item["status"] == "update":
        item["highlights"] = _try(lambda: _graphify_notes(net, item["installed"], latest))
        if _installer(exe):
            item["update_with"] = f"graphify-update --version {latest}"
            if net.ver(latest) > net.ver(cm.TESTED_GRAPHIFY):
                item["note"] = f"newer than the version keel is tested with ({cm.TESTED_GRAPHIFY}); graphify-update tries it and goes back if the code map stops working"
        else:
            item["note"] = f"{exe} was not installed with uv or pipx: update it the way it was installed"
    return item


SAMPLE = {"app.py": "from lib import helper\n\n\nclass View:\n    def post(self):\n        return helper()\n",
          "lib.py": "def helper():\n    return leaf()\n\n\ndef leaf():\n    return 1\n",
          "ui.ts": "export function draw() {\n  return size()\n}\n\nexport function size() {\n  return 1\n}\n"}


def codemap_works():
    """Build a graph of a small sample and ask what it must know. None when all is well, else what is wrong."""
    cm = _codemap()
    with tempfile.TemporaryDirectory(prefix="keel-graphify-") as tmp:
        for name, text in SAMPLE.items():
            (Path(tmp) / name).write_text(text, encoding="utf-8")
        for change in (False, True):  # a first build and a refresh are different graphify commands
            if change:
                with open(Path(tmp) / "lib.py", "a", encoding="utf-8") as f:
                    f.write("\n\ndef added():\n    return helper()\n")
            err = cm.refresh(Path(tmp), ".", force=True, timeout=240)
            if err:
                return err
            g = cm.Graph(Path(tmp), ".", [])
            calls = {(g.full(e["source"]), g.full(t)) for t, edges in g.into.items() for e in edges}
            want = {("View.post", "helper"), ("helper", "leaf"), ("draw", "size")} | ({("added", "helper")} if change else set())
            if want - calls:
                return "calls missing from the graph: " + ", ".join(f"{a} -> {b}" for a, b in sorted(want - calls))
    return None


def graphify_update(root, version=None, dry_run=True):
    net, cm = _module("hooks/update_notice.py", "keel_update_notice"), _codemap()
    version = version or cm.TESTED_GRAPHIFY
    if not net.VERSION_RE.match(version):
        raise SystemExit(f"not a version: {version}")
    exe = cm.find_graphify()
    if exe:
        tool, before, extras = _installer(exe), net.graphify_version(exe), _extras(exe)
        if not tool:
            raise SystemExit(f"{exe} was not installed with uv or pipx: update it the way it was installed")
    else:
        tool, before, extras = next((t for t in ("uv", "pipx") if shutil.which(t)), None), None, ""
    if not tool or not shutil.which(tool):
        raise SystemExit(f"{tool or 'uv or pipx'} is not on this machine")
    cmd = _install_cmd(tool, version, extras)
    res = {"from": before, "to": version, "command": " ".join(cmd), "dry_run": dry_run}
    if dry_run or before == version:
        return dict(res, unchanged=True) if before == version else res

    def install(c):
        r = subprocess.run([shutil.which(c[0]) or c[0], *c[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=540)
        return None if r.returncode == 0 else ((r.stderr or r.stdout).strip()[-400:] or f"exit {r.returncode}")
    err = install(cmd)
    if not err:
        now = cm.find_graphify()
        found = net.graphify_version(now) if now else None
        err = codemap_works() if found == version else f"graphify reports {found} after the install"
    if not err:
        return dict(res, ok=True, checked="built and refreshed a sample graph; the known calls are there")
    res.update(ok=False, problem=err)
    if before:
        back = install(_install_cmd(tool, before, extras))
        res["restored"] = before if not back else None
        if back:
            res["restore_problem"] = back
    return res


# ---------------------------------------------------------------------- others
def _gitleaks(net):
    exe = shutil.which("gitleaks")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    m = re.search(r"\d+(\.\d+){1,3}", out)
    have = m.group(0) if m else None
    latest = str(json.loads(net.get("https://api.github.com/repos/gitleaks/gitleaks/releases/latest")).get("tag_name") or "").lstrip("v")
    return {"id": "gitleaks", "name": "gitleaks (secret scan)", "installed": have, "latest": latest, "status": _status(net.ver, have, latest),
            "note": "your own tool: update it the way you installed it (brew, apt, go install, release file)"}


def _skills(root):
    from . import skillimport
    out = []
    for name in skillimport.imported(root):
        item = {"id": f"skills:{name}", "name": f"skills from {name}", "installed": None, "latest": None}
        try:
            r = skillimport.update(root, load_state(root), name, dry_run=True)
        except (SystemExit, OSError, subprocess.SubprocessError) as e:
            out.append(dict(item, status="unknown", note=str(e)[:200]))
            continue
        item.update(installed=(r["from"] or "")[:9] or None, latest=(r["to"] or "")[:9] or None, skills=r["skills"],
                    status="update" if any(s["status"] == "to update" for s in r["skills"]) else "current")
        if item["status"] == "update":
            item["update_with"] = f"skill-update {name}"
        out.append(item)
    return out


def _bundled():
    out = []
    for p in sorted((TEMPLATES / "vendor").glob("*/VENDOR.json")):
        v = read_json(p) or {}
        out.append(f"{p.parent.name} @ {str(v.get('commit'))[:9]}")
    return {"id": "bundled", "name": "bundled skills", "installed": ", ".join(out), "latest": None, "status": "info",
            "note": "reviewed and pinned by keel; newer versions come with a keel update"}


def check(root):
    """Every part on its own: one source that does not answer must not hide the others."""
    root = Path(root)
    net = _module("hooks/update_notice.py", "keel_update_notice")
    jobs = [("keel", lambda: _keel(root, net)), ("project", lambda: _project(root, net)), ("graphify", lambda: _graphify(root, net)),
            ("gitleaks", lambda: _gitleaks(net)), ("skills", lambda: _skills(root)), ("bundled", _bundled)]

    def one(job):
        try:
            r = job[1]()
        except Exception as e:  # network and format errors of other people's services
            return [{"id": job[0], "name": job[0], "status": "unknown", "note": f"could not check: {str(e)[:160] or type(e).__name__}"}]
        return r if isinstance(r, list) else [r] if r else []
    with ThreadPoolExecutor(len(jobs)) as pool:
        items = [i for r in pool.map(one, jobs) for i in r]
    for i in items:
        i["mark"] = MARK[i["status"]]
    keel = next((i for i in items if i["id"] == "keel"), {})
    if keel.get("latest") and setup_dir(root).is_dir():
        import time
        net.write_cache(str(root), checked=time.time(), keel=keel["latest"], title=next((h["title"] for h in keel.get("highlights") or []), ""))
    return {"items": items, "updates": [i["id"] for i in items if i["status"] == "update"]}
