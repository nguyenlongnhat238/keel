#!/usr/bin/env python3
"""For keel's maintainers: what has to be true before a version goes out. Every command ends with an exit code other than 0 when it is not.

  python3 tools/release.py version X.Y.Z   write the number into plugin.json and templates/manifest.json
  python3 tools/release.py notes           the section of this version in CHANGELOG.md
  python3 tools/release.py secrets [REV]   look for secrets in every commit after REV (default: the last version tag)
  python3 tools/release.py check           all of it: version, changelog, clean tree, secrets, `claude plugin validate`, tests
  python3 tools/release.py check --quick   without validate and tests, for a place that has just run them (CI)
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEEL = ROOT / "plugins/keel"
VERSION = re.compile(r"\d+\.\d+\.\d+")


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")


def numbers():
    return {"plugin.json": json.loads((KEEL / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"],
            "manifest.json": json.loads((KEEL / "templates/manifest.json").read_text(encoding="utf-8"))["template_version"]}


def sections():
    """[(version, headline, text)] of the changelog, newest first."""
    parts = re.split(r"^## ", (KEEL / "CHANGELOG.md").read_text(encoding="utf-8"), flags=re.M)[1:]
    out = []
    for p in parts:
        head, _, body = p.partition("\n")
        version, _, title = head.partition(":")
        out.append((version.strip(), title.strip(), body.strip()))
    return out


def set_version(new):
    if not VERSION.fullmatch(new):
        sys.exit(f"{new} is not a version like 1.2.3")
    for path, key in ((KEEL / ".claude-plugin/plugin.json", "version"), (KEEL / "templates/manifest.json", "template_version")):
        text = path.read_text(encoding="utf-8")
        text, n = re.subn(r'("%s":\s*)"[^"]*"' % key, r'\1"%s"' % new, text, count=1)
        if not n:
            sys.exit(f"{path}: no {key}")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)


def version_problem(tag=None):
    found = numbers()
    if len(set(found.values())) != 1:
        return f"different versions: {found}"
    version, (top, title, body) = found["plugin.json"], sections()[0]
    if top != version or not title or not body:
        return f"CHANGELOG.md must start with `## {version}: headline` and a text below it; it starts with {top}"
    if tag and tag != "v" + version:
        return f"the tag is {tag}, the version is {version}"
    if not tag and git("rev-parse", "-q", "--verify", f"refs/tags/v{version}").returncode == 0 and git("rev-parse", f"v{version}^{{commit}}").stdout != git("rev-parse", "HEAD").stdout:
        return f"v{version} is released already: raise the number"
    return None


def last_tag():
    """The version tag before HEAD; a tag on HEAD itself is the release that is being made."""
    r = git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "HEAD^")
    return r.stdout.strip() if r.returncode == 0 else None


def secrets_problem(since=None):
    """keel's own scanner, over the commits themselves: a secret that was added and removed again is still in the history."""
    sys.path.insert(0, str(KEEL / "templates/hooks"))
    import _keel_hooklib as lib
    import secret_scan
    since = since or last_tag()
    if since and git("rev-parse", "-q", "--verify", since + "^{commit}").returncode:
        return f"unknown revision {since}; in CI, fetch the whole history"
    try:
        scan = secret_scan.Scan(lib.load_config(str(ROOT)), str(ROOT), 600)
        scan.look_for_env_values(str(ROOT))
        scan.commits(str(ROOT), ["HEAD"] + ([f"^{since}"] if since else []))
        return scan.message("push")
    except Exception as e:  # what could not be scanned is not clean
        return f"the scan failed: {e}"


def tree_problem():
    out = git("status", "--porcelain").stdout
    return f"uncommitted changes:\n{out}" if out else None


def run(*cmd):
    exe = shutil.which(cmd[0])
    if not exe:
        return f"{cmd[0]} is not installed"
    r = subprocess.run([exe, *cmd[1:]], cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    return r.stdout[-3000:] if r.returncode else None


def check(quick, tag):
    steps = [("version and changelog", lambda: version_problem(tag)), ("nothing uncommitted", tree_problem), ("no secrets in the new commits", secrets_problem)]
    if not quick:
        steps += [("plugin is valid", lambda: run("claude", "plugin", "validate", "plugins/keel")), ("marketplace is valid", lambda: run("claude", "plugin", "validate", ".")),
                  ("plugin passes the directory checks", lambda: run("claude", "plugin", "validate", "--profile", "directory", "--strict", "plugins/keel")),
                  ("tests", lambda: run(sys.executable, "tools/test.py"))]
    bad = 0
    for name, step in steps:
        problem = step()
        print(f"{'FAIL' if problem else ' ok '}  {name}", flush=True)
        if problem:
            bad += 1
            print("      " + problem.strip().replace("\n", "\n      "), flush=True)
    print(f"\nnot ready: {bad} of {len(steps)} checks failed" if bad else f"\nready: {numbers()['plugin.json']}")
    return 1 if bad else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version").add_argument("number")
    sub.add_parser("notes")
    sub.add_parser("secrets").add_argument("since", nargs="?")
    c = sub.add_parser("check")
    c.add_argument("--quick", action="store_true")
    c.add_argument("--tag", help="the tag must be this version")
    a = p.parse_args(argv)
    if a.cmd == "version":
        set_version(a.number)
    elif a.cmd == "notes":
        version, title, body = sections()[0]
        if version != numbers()["plugin.json"]:
            sys.exit(f"CHANGELOG.md starts with {version}")
        print(f"**{title}**\n\n{body}")
    elif a.cmd == "secrets":
        problem = secrets_problem(a.since)
        print(problem or f"no secrets in the commits after {a.since or last_tag() or 'the beginning'}")
        return 1 if problem else 0
    else:
        return check(a.quick, a.tag)
    return 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
