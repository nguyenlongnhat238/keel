#!/usr/bin/env python3
"""For keel's maintainers: compare the bundled third-party skills and the pinned graphify with their sources.

  python3 tools/vendor.py                 what is behind, with the changed files
  python3 tools/vendor.py diff NAME       the changes themselves; read them before updating: skills are instructions to Claude
  python3 tools/vendor.py update NAME     write the newest version of the files keel already bundles, and the new commit

Files that are new in the source are reported, never added by themselves.
"""
import difflib
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

KEEL = Path(__file__).resolve().parent.parent / "plugins/keel"
VENDOR = KEEL / "templates/vendor"


def git(d, *args):
    r = subprocess.run(["git", "-C", str(d), *args], capture_output=True, timeout=180)
    if r.returncode:
        raise SystemExit(f"git {args[0]}: {r.stderr.decode()[-300:]}")
    return r.stdout


def skill_files(repo, commit, skill, base):
    """{relative path: bytes} of one skill in the source, wherever its folder is."""
    paths = git(repo, "ls-tree", "-r", "--name-only", commit).decode().splitlines()
    dirs = [p[: -len("SKILL.md")] for p in paths if p.endswith(f"/{skill}/SKILL.md") and p.startswith(base)]
    if len(dirs) != 1:
        return None
    git(repo, "checkout", "-q", commit, "--", dirs[0])  # downloads the files in one go
    return {p[len(dirs[0]):]: git(repo, "show", f"{commit}:{p}") for p in paths if p.startswith(dirs[0])}


def adapt(name, data):
    """What keel changes in a bundled file: skill names lose the plugin's prefix, which does not exist in a project, a mention
    of a skill keel does not bundle goes, and a review is done by the project's own agent, once."""
    if name == "motion":  # the source serves the docs through its own server; keel's copy points at the public index
        return data.replace(b"The latest docs are available via the Motion MCP. Search it with the `docs` skill (`skill://motion/docs/SKILL.md`).",
                            b"The current docs are indexed at https://motion.dev/llms.txt: look an API up there before a non-trivial animation.")
    if name != "superpowers":
        return data
    data = re.sub(rb"(?m)^\*\*Executing a plan\?\*\* .*$", b"**Running `/finish-task`?** Its review step is this review; don't add a second one.", data)
    data = data.replace(b"Dispatch a `general-purpose` subagent, filling",
                        b"Dispatch the project's `reviewer` agent (a `general-purpose` subagent when the project has none), filling")
    return data.replace(b"superpowers:", b"").replace(b" (writing-skills)", b"")


def compare(name, tmp):
    meta = json.loads((VENDOR / name / "VENDOR.json").read_text(encoding="utf-8"))
    url, base = re.match(r"(\S+)(?: \((\S+)\))?$", meta["repo"]).groups()
    repo = Path(tmp) / name
    subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", url, str(repo)], check=True, timeout=180)
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    out = {"commit": meta["commit"], "head": head, "changed": {}, "new": [], "gone": [], "local": []}
    for skill in dict.fromkeys(s for g in meta["groups"].values() for s in g):  # a skill can be in two groups
        now, then = skill_files(repo, head, skill, base or ""), skill_files(repo, meta["commit"], skill, base or "")
        if now is None:
            out["gone"].append(skill)
            continue
        mine = {p.relative_to(VENDOR / name / skill).as_posix(): p for p in (VENDOR / name / skill).rglob("*") if p.is_file()}
        for rel, p in sorted(mine.items()):
            have = p.read_bytes()
            if then and rel in then and adapt(name, then[rel]) != have:
                out["local"].append(f"{skill}/{rel}")  # changed by hand here: never overwritten
            elif rel not in now:
                out["gone"].append(f"{skill}/{rel}")
            elif adapt(name, now[rel]) != have:
                out["changed"][f"{skill}/{rel}"] = (have, adapt(name, now[rel]))
        out["new"] += [f"{skill}/{r}" for r in sorted(now) if r not in mine and r not in (then or {})]
    return out


def main(argv):
    cmd, names = (argv[0] if argv else "check"), argv[1:] or sorted(p.parent.name for p in VENDOR.glob("*/VENDOR.json"))
    if cmd not in ("check", "diff", "update") or (cmd == "update" and not argv[1:]):
        raise SystemExit(__doc__)
    with tempfile.TemporaryDirectory(prefix="keel-vendor-") as tmp:
        with ThreadPoolExecutor() as pool:
            results = list(pool.map(lambda n: compare(n, tmp), names))
        for name, r in zip(names, results):
            print(f"{name}: {r['commit'][:9]} -> {r['head'][:9]}, " + (f"{len(r['changed'])} bundled files differ" if r["changed"] else "bundled files are current"))
            for label in ("changed", "new", "gone", "local"):
                for f in r[label]:
                    print(f"  {'changed here by hand, left alone' if label == 'local' else label}: {f}")
            if cmd == "diff":
                for f, (a, b) in r["changed"].items():
                    print("".join(difflib.unified_diff(a.decode().splitlines(True), b.decode().splitlines(True), f"keel/{f}", f"source/{f}")))
            if cmd == "update":
                for f, (_, b) in r["changed"].items():
                    (VENDOR / name / f).write_bytes(b)
                meta = VENDOR / name / "VENDOR.json"
                meta.write_text(meta.read_text(encoding="utf-8").replace(r["commit"], r["head"]), encoding="utf-8")
                print(f"  updated; review `git diff {meta.parent.relative_to(KEEL.parent.parent)}` and run the tests")
    if cmd == "check" and not argv[1:]:
        pin = re.search(r'TESTED_GRAPHIFY = "([\d.]+)"', (KEEL / "templates/codemap/codemap.py").read_text(encoding="utf-8")).group(1)
        with urllib.request.urlopen("https://pypi.org/pypi/graphifyy/json", timeout=30) as f:
            print(f"graphify: tested {pin}, newest {json.load(f)['info']['version']}")


if __name__ == "__main__":
    main(sys.argv[1:])
