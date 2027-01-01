#!/usr/bin/env python3
"""Code map: who defines, calls and is called by a function, across every repository of this project.

graphify (https://github.com/Graphify-Labs/graphify, optional, installed by the user) parses the code locally into a
graph; this script builds it, refreshes it when the code has changed, and answers from it. A static graph misses calls
it cannot resolve (task.delay(), decorators, serializer fields, names in strings), so `callers` always adds a plain text
search and shows separately what only the text search found. Without graphify the text search still answers.

Code only: no model, no API key, no network. Graphs live in .claude/.cache/codemap/, never inside a repository, and
compressed, so that a plain `grep -r` over the project does not print megabytes of JSON.

  codemap.py def NAME                 where it is defined
  codemap.py callers NAME [--depth N] who calls, extends or references it
  codemap.py callees NAME             what it calls
  codemap.py outline FILE             symbols of a file, with line numbers
  codemap.py build | status
NAME is a function, class or component; Class.method or path/file.py:name picks one of several.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

VERSION = "1.1.0"
TESTED_GRAPHIFY = "0.9.138"
ROOT = Path(__file__).resolve().parents[3]
CACHE = ".claude/.cache/codemap"
SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", ".venv", "venv", "__pycache__", "target", ".next",
             ".nuxt", "coverage", ".claude", "graphify-out"}
# never searched: secrets, lock files, generated or binary-like files, prose
NO_TEXT = [".env", ".env.*", "*.env", "*.lock", "*lock.json", "*lock.yaml", "*.min.*", "*.map", "*.svg", "*.md", "*.csv",
           "*.pem", "*.key"]
CALL = {"calls": "", "indirect_call": "indirect", "inherits": "extends", "implements": "implements",
        "references": "reference"}
TEST = re.compile(r"(^|/)(tests?|__tests__|spec|e2e|mocks?|__mocks__)/|(^|/)test_|[._-](test|spec)\.\w+$|_test\.\w+$")
IMPORT = re.compile(r"^\s*(import\b|from\s+\S+\s+import\b|export\s+\{[^}]*\}\s+from\b|using\s|use\s)")
MAX_TEXT = 15
MAX_GRAPH = 40


# ---------------------------------------------------------------- repositories
def repos(root):
    try:
        cfg = json.loads((root / ".claude/keel/hooks/keel-hooks.json").read_text(encoding="utf-8"))
        paths = [p for p in cfg.get("repos") or [] if isinstance(p, str)]
    except (OSError, ValueError, AttributeError):
        paths = []
    return [p for p in (paths or ["."]) if (root / p).is_dir()]


def out_dir(root, repo):
    slug = re.sub(r"[^\w.-]+", "_", repo).strip("._") or "root"
    return root / CACHE / slug


def git(repo_dir, *args):
    try:
        r = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def fingerprint(repo_dir):
    """Changes whenever the code may have changed: commit + every uncommitted file with its size and time."""
    h = hashlib.sha256()
    # `-- .` keeps to this folder when it is only a part of a larger repository
    status = git(repo_dir, "status", "--porcelain", "-uall", "-z", "--", ".", ":!.claude")
    if status is not None:
        top = (git(repo_dir, "rev-parse", "--show-toplevel") or "").strip() or str(repo_dir)
        h.update((git(repo_dir, "rev-parse", "HEAD") or "").encode())
        files = [os.path.join(top, e[3:] if len(e) > 3 and e[2] == " " else e) for e in status.split("\0") if e]
        h.update(status.encode())
    else:
        files = []
        for d, dirs, names in os.walk(str(repo_dir)):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
            files += [os.path.join(d, n) for n in sorted(names)]
    for f in files:
        try:
            s = os.stat(f)
            h.update(f"{f}\0{s.st_size}\0{s.st_mtime_ns}".encode("utf-8", "replace"))
        except OSError:
            pass
    return h.hexdigest()


# -------------------------------------------------------------------- graphify
def find_graphify():
    exe = shutil.which("graphify")
    if exe:
        return exe
    for d in ("~/.local/bin", "~/.local/share/uv/tools/graphifyy/bin", "~/AppData/Roaming/Python/Scripts"):
        for n in ("graphify", "graphify.exe"):  # editors started from the desktop often lack ~/.local/bin on PATH
            p = Path(os.path.expanduser(d)) / n
            if p.is_file() and os.access(str(p), os.X_OK):
                return str(p)
    return None


def graphify_version(exe):
    try:
        return subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def run_graphify(exe, root, repo, first, timeout):
    env = dict(os.environ, GRAPHIFY_OUT=str(out_dir(root, repo) / "work"), GRAPHIFY_BACKEND="none", GRAPHIFY_QUERY_LOG_DISABLE="1")
    cmd = [exe] + (["extract", ".", "--code-only"] if first else ["update", "."]) + ["--no-cluster"]
    try:
        r = subprocess.run(cmd, cwd=str(root / repo), env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"took longer than {timeout}s"
    except OSError as e:
        return str(e)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).decode("utf-8", "replace").strip().splitlines()
        return tail[-1][:200] if tail else f"exit {r.returncode}"
    return None


def unpack(out):
    """graphify's own files from the last run, so that it re-reads only what changed."""
    work = out / "work"
    shutil.rmtree(str(work), ignore_errors=True)
    work.mkdir(parents=True)
    try:
        with tarfile.open(str(out / "work.tgz")) as t:
            t.extractall(str(work), **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    except (OSError, tarfile.TarError, EOFError):
        shutil.rmtree(str(work), ignore_errors=True)
        work.mkdir(parents=True)
    return (work / "graph.json").is_file()


def pack(out):
    """Keep what lookups need in index.gz and graphify's files in work.tgz."""
    data = json.loads((out / "work/graph.json").read_text(encoding="utf-8"))
    seen = ("source_file", "source_location")
    nodes = [{k: n.get(k) for k in ("id", "label", "file_type") + seen} for n in data.get("nodes") or []
             if n.get("file_type") in ("code", "concept")]
    edges = [dict({k: e.get(k) for k in ("source", "target", "relation", "confidence") + seen},
                  also_seen=[{k: s.get(k) for k in seen} for s in e.get("also_seen") or []])
             for e in data.get("links") or data.get("edges") or [] if e.get("relation") in CALL or e.get("relation") == "method"]
    with gzip.open(str(out / "index.tmp"), "wt", encoding="utf-8", compresslevel=3) as f:
        json.dump({"nodes": nodes, "edges": edges}, f)
    with tarfile.open(str(out / "work.tmp"), "w:gz", compresslevel=1) as t:
        t.add(str(out / "work"), arcname=".")
    os.replace(str(out / "index.tmp"), str(out / "index.gz"))
    os.replace(str(out / "work.tmp"), str(out / "work.tgz"))


def refresh(root, repo, force=False, timeout=90):
    """Make the graph match the code. Returns (note or None); the old graph stays usable when this fails."""
    out = out_dir(root, repo)
    graph, stamp, lock = out / "index.gz", out / "keel-stamp", out / "keel-lock"
    sig = fingerprint(root / repo)
    try:
        if graph.is_file() and not force and stamp.read_text(encoding="utf-8") == sig:
            return None
    except OSError:
        pass
    exe = find_graphify()
    if not exe:
        return ("graphify is not installed, the graph may be out of date" if graph.is_file()
                else "graphify is not installed: text search only")
    out.mkdir(parents=True, exist_ok=True)
    try:
        if time.time() - lock.stat().st_mtime > 600:
            lock.unlink()  # left behind by a killed run
    except OSError:
        pass
    try:
        os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return "another agent is refreshing the graph, line numbers may be slightly off"
    built_by = out / "keel-graphify"
    try:
        have = graphify_version(exe)
        try:
            same = built_by.read_text(encoding="utf-8") == have
        except OSError:
            same = False
        # another graphify version reads the code differently: start over instead of mixing two graphs
        err = run_graphify(exe, root, repo, not (unpack(out) and same), timeout)
        if err:
            return f"graph not refreshed ({err})"
        try:
            pack(out)
        except (OSError, ValueError, KeyError) as e:
            return f"graph not refreshed (unreadable graphify output: {str(e)[:100]})"
        stamp.write_text(sig, encoding="utf-8")
        built_by.write_text(have, encoding="utf-8")
        return None
    finally:
        shutil.rmtree(str(out / "work"), ignore_errors=True)
        try:
            lock.unlink()
        except OSError:
            pass


# ----------------------------------------------------------------------- graph
class Graph:
    def __init__(self, root, repo, others):
        self.repo = repo
        self.nodes, self.into, self.out, self.owner = {}, {}, {}, {}
        try:
            with gzip.open(str(out_dir(root, repo) / "index.gz"), "rt", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, EOFError):
            data = {}
        nested = tuple(p.rstrip("/") + "/" for p in others if repo == ".") + (".claude/",)
        for n in data.get("nodes") or []:
            f = n.get("source_file") or ""
            if n.get("file_type") in ("code", "concept") and not f.startswith(nested):
                self.nodes[n["id"]] = n
        for e in data.get("links") or data.get("edges") or []:
            s, t, rel = e.get("source"), e.get("target"), e.get("relation")
            if s not in self.nodes or t not in self.nodes:
                continue
            if rel == "method":
                self.owner[t] = s
            elif rel in CALL:
                self.into.setdefault(t, []).append(e)
                self.out.setdefault(s, []).append(e)

    def name(self, i):
        return self.nodes[i].get("label", "").strip().lstrip(".").replace("()", "")

    def full(self, i):
        o = self.owner.get(i)
        return f"{self.name(o)}.{self.name(i)}" if o else self.name(i)

    def file(self, i):
        return self.nodes[i].get("source_file") or ""

    def is_file(self, i):
        return self.name(i).rsplit("/", 1)[-1] == os.path.basename(self.file(i))

    def where(self, i):
        return f"{show(self.repo, self.file(i))}:{line_of(self.nodes[i])}"

    def find(self, query):
        path, name = split_name(query)
        cls, _, meth = name.rpartition(".")
        hits = []
        for i in self.nodes:
            f = self.file(i)
            if not f or (path and not ("/" + show(self.repo, f)).endswith("/" + path)):
                continue
            if self.name(i) == name or (cls and self.name(i) == meth and i in self.owner
                                        and self.name(self.owner[i]) == cls.rsplit(".", 1)[-1]):
                if not self.is_file(i):
                    hits.append(i)
        return sorted(hits, key=lambda i: (is_test(self.file(i)), self.file(i), line_of(self.nodes[i])))


def split_name(query):
    q = re.sub(r"^\./", "", query.strip().replace("()", ""))
    m = re.match(r"^(.+\.\w+):([\w.$]+)$", q)
    return (m.group(1), m.group(2)) if m else ("", q.lstrip("."))


def line_of(x):
    m = re.search(r"\d+", str(x.get("source_location") or ""))
    return int(m.group()) if m else 0


def show(repo, f):
    return f if repo == "." else f"{repo.rstrip('/')}/{f}"


def is_test(f):
    return bool(TEST.search(f))


def sites(e):
    """Every place an edge was seen: [(file, line)]."""
    return sorted({(s.get("source_file") or "", line_of(s)) for s in [e] + list(e.get("also_seen") or [])})


# ----------------------------------------------------------------- text search
def text_search(root, repo, word, others):
    """[(file, line, text)] of whole-word matches in tracked and new files; ignored and secret files are left out."""
    d = root / repo
    spec = ["."] + [f":(exclude,glob)**/{p}" for p in NO_TEXT] + [":(exclude).claude"]
    if repo == ".":
        spec += [f":(exclude){p}" for p in others]
    inside = git(d, "rev-parse", "--is-inside-work-tree") is not None
    if not inside:
        spec += [f":(exclude,glob)**/{x}/**" for x in sorted(SKIP_DIRS)]
    cmd = ["git", "-C", str(d), "grep", "-nIwF", "-z", "--no-color"] + (["--untracked"] if inside else ["--no-index"])
    try:
        r = subprocess.run(cmd + ["-e", word, "--"] + spec, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode not in (0, 1):
        return None
    hits = []
    for ln in r.stdout.decode("utf-8", "replace").split("\n"):
        p = ln.split("\0", 2)
        if len(p) == 3 and p[1].isdigit():
            hits.append((p[0], int(p[1]), p[2].strip()))
    return hits


# -------------------------------------------------------------------- commands
def load(root):
    rs = repos(root)
    graphs, notes = [], []
    for r in rs:
        others = [x for x in rs if x != r]
        note = refresh(root, r)
        if note:
            notes.append((r, note))
        graphs.append((Graph(root, r, others), others))
    for text in dict.fromkeys(n for _, n in notes):
        which = [r for r, n in notes if n == text]
        print(f"! {text}" + ("" if len(which) == len(rs) else f" [{', '.join(which)}]"))
    return graphs


def print_defs(found):
    for g, i in found[:20]:
        print(f"  {g.where(i)}  {g.full(i)}")
    if len(found) > 20:
        print(f"  … {len(found) - 20} more")


def definitions(graphs, name):
    return [(g, i) for g, _ in graphs for i in g.find(name)]


def text_section(root, graphs, name, seen, title):
    """Print the matches that are not in `seen` {(shown file, line)}. Returns (number printed or counted, search worked)."""
    word = split_name(name)[1].rsplit(".", 1)[-1]
    rows, imports, ok = [], 0, True
    for g, others in graphs:
        hits = text_search(root, g.repo, word, others)
        if hits is None:
            ok = False
            continue
        for f, n, t in hits:
            f = show(g.repo, f)
            if (f, n) in seen:
                continue
            if IMPORT.match(t):
                imports += 1
            else:
                rows.append((is_test(f), f, n, t))
    if not rows:
        if imports and not seen:
            print(f"{title}: only {imports} import lines")
        return imports, ok
    rows.sort()
    print(f"{title}: {len(rows)}" + (f" (+{imports} import lines)" if imports else ""))
    for _, f, n, t in rows[:MAX_TEXT]:
        print(f"  {f}:{n}  {t[:140]}")
    if len(rows) > MAX_TEXT:
        print(f"  … {len(rows) - MAX_TEXT} more; narrow down with Grep")
    return len(rows), ok


def cmd_def(root, a):
    graphs = load(root)
    found = definitions(graphs, a.name)
    if found:
        print(f"Defined: {len(found)}")
        print_defs(found)
        return
    n, _ = text_section(root, graphs, a.name, set(), "Not in the graph. Text matches")
    if not n:
        print(f"No symbol or text '{a.name}'. Check the spelling, or search a part of the name with Grep.")


def cmd_callers(root, a):
    graphs = load(root)
    found = definitions(graphs, a.name)
    seen = set()
    if found:
        print(f"Defined: {len(found)}" + (" (callers of all of them; pick one with Class.method or file:name)" if len(found) > 1 else ""))
        print_defs(found)
    rows, done = [], set(found and [(g.repo, i) for g, i in found])
    level = found
    for depth in range(1, a.depth + 1):
        nxt = []
        for g, i in level:
            if depth == 1:
                seen.add((show(g.repo, g.file(i)), line_of(g.nodes[i])))
            for e in g.into.get(i, []):
                s = e["source"]
                kind = CALL[e["relation"]] or ("inferred" if e.get("confidence") not in (None, "EXTRACTED") else "")
                for f, n in sites(e):
                    rows.append((depth, is_test(f), show(g.repo, f), n, g.full(s), kind, g.full(i) if depth > 1 or len(found) > 1 else ""))
                    if depth == 1:
                        seen.add((show(g.repo, f), n))
                if (g.repo, s) not in done:
                    done.add((g.repo, s))
                    nxt.append((g, s))
        level = nxt
    if found:
        rows = sorted(set(rows))
        print(f"Callers in the graph: {len(rows)}")
        for d, _, f, n, who, kind, of in rows[:MAX_GRAPH]:
            print(f"  {'  ' * (d - 1)}{f}:{n}  in {who}" + (f" -> {of}" if of else "") + (f"  [{kind}]" if kind else ""))
        if len(rows) > MAX_GRAPH:
            print(f"  … {len(rows) - MAX_GRAPH} more")
    n, ok = text_section(root, graphs, a.name, seen, "Only found by text search (may be real calls the graph cannot resolve; open them)"
                         if found else "Not in the graph. Text matches")
    if not ok:
        print("! text search failed in a repository: search with Grep before concluding anything")
    if not rows and not n:
        print("Nothing found. That is not proof: check names built at runtime, URL strings, config, and callers outside these repositories.")


def cmd_callees(root, a):
    graphs = load(root)
    found = definitions(graphs, a.name)
    if not found:
        print(f"'{a.name}' is not in the graph; read it with Grep and Read.")
        return
    for g, i in found[:10]:
        print(f"{g.where(i)}  {g.full(i)}")
        rows, outside = [], set()
        for e in g.out.get(i, []):
            t = e["target"]
            if not g.file(t):
                outside.add(g.name(t))
                continue
            rows += [(n, g.full(t), g.where(t), CALL[e["relation"]]) for f, n in sites(e) if f == g.file(i)]
        for n, who, at, kind in sorted(set(rows))[:MAX_GRAPH]:
            print(f"  L{n}  {who}  {at}" + (f"  [{kind}]" if kind else ""))
        if outside:
            print("  libraries: " + ", ".join(sorted(outside)[:20]))
        if not rows and not outside:
            print("  no resolved calls; read the body")
    if len(found) > 10:
        print(f"… {len(found) - 10} more definitions; pick one with Class.method or file:name")


def cmd_outline(root, a):
    want = os.path.normpath(a.file).replace(os.sep, "/")
    if os.path.isabs(want):
        want = os.path.relpath(want, str(root)).replace(os.sep, "/")
    files = {}
    for g, _ in load(root):
        for i in g.nodes:
            f = g.file(i)
            if f and ("/" + show(g.repo, f)).endswith("/" + want) and line_of(g.nodes[i]) and not g.is_file(i):
                files.setdefault(show(g.repo, f), []).append((line_of(g.nodes[i]), g.full(i)))
    if not files:
        print(f"'{a.file}' has no symbols in the graph; open it with Read.")
    if len(files) > 5:
        print(f"{len(files)} files match; give more of the path:")
        print("\n".join(f"  {f}" for f in sorted(files)[:20]))
        return
    for f, syms in sorted(files.items()):
        print(f)
        for n, s in sorted(set(syms)):
            print(f"  L{n}  {s}")


def cmd_build(root, a):
    failed = False
    for r in repos(root):
        t = time.time()
        note = refresh(root, r, force=True, timeout=540)
        failed = failed or bool(note)
        g = Graph(root, r, [x for x in repos(root) if x != r])
        print(f"{r}: " + (note or f"{len(g.nodes)} symbols, {sum(map(len, g.out.values()))} relations, {time.time() - t:.0f}s"))
    return 1 if failed else 0


def cmd_status(root, a):
    exe = find_graphify()
    ver = graphify_version(exe) if exe else ""
    print(f"graphify: {ver or exe}" if exe else f"graphify: not installed (tested with graphifyy=={TESTED_GRAPHIFY})")
    for r in repos(root):
        out = out_dir(root, r)
        try:
            fresh = (out / "keel-stamp").read_text(encoding="utf-8") == fingerprint(root / r)
        except OSError:
            fresh = False
        print(f"{r}: " + ("no graph yet" if not (out / "index.gz").is_file() else
                          "up to date" if fresh else "changed since the last build, refreshes on the next lookup"))


def utf8_streams():
    """Input and output in UTF-8 with plain line ends; Windows would use an old code page."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors=s.errors, newline=None if s is sys.stdin else "\n")


def main(argv=None):
    utf8_streams()
    ap = argparse.ArgumentParser(prog="codemap.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd")
    for n, f in (("def", cmd_def), ("callers", cmd_callers), ("callees", cmd_callees)):
        p = sub.add_parser(n)
        p.add_argument("name")
        p.set_defaults(fn=f)
        if n == "callers":
            p.add_argument("--depth", type=int, default=1, choices=(1, 2, 3))
    p = sub.add_parser("outline")
    p.add_argument("file")
    p.set_defaults(fn=cmd_outline)
    sub.add_parser("build").set_defaults(fn=cmd_build)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    return a.fn(Path(a.project).resolve() if a.project else ROOT, a) or 0


if __name__ == "__main__":
    sys.exit(main())
