#!/usr/bin/env python3
"""PreToolUse hook (Bash): scan changes for secrets before `git commit` / `git push`.

Uses gitleaks when available (secret_scan.use_gitleaks), else a built-in regex
scanner over added lines. Exit 2 blocks; internal errors fail closed.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402

RULES = [
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private-key", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("github-pat", re.compile(r"github_pat_[A-Za-z0-9_]{22,}")),
    ("gitlab-token", re.compile(r"glpat-[A-Za-z0-9_-]{20,}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("stripe-live-key", re.compile(r"sk_live_[0-9a-zA-Z]{24,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
]
GENERIC = re.compile(
    r"""(?i)(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)"?'?\s*[:=]\s*["']?([^\s"'#]{8,})""")
PLACEHOLDERS = ("${", "<", ">", "xxx", "changeme", "example", "your_", "dummy",
                "placeholder", "***")


def is_placeholder(v):
    low = v.lower()
    if any(p in low for p in PLACEHOLDERS) or len(set(v)) == 1:
        return True
    # code references rather than literals: foo(), a[b], $VAR, %s, {x}
    return v[0] in "$%{" or any(c in v for c in "()[]")


def scan_diff(diff, cfg):
    """Return [(file, line, rule, value)] for added lines in a unified diff."""
    findings, seen = [], set()
    fname, lineno, in_hunk = "?", 0, False
    for raw in diff.splitlines():
        if raw.startswith("diff --git"):
            in_hunk = False
            m = re.match(r"diff --git a/.* b/(.*)$", raw)
            fname = m.group(1) if m else "?"
            continue
        if raw.startswith("@@"):
            in_hunk = True
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", raw)
            lineno = int(m.group(1)) if m else 0
            continue
        if not in_hunk:
            if raw.startswith("+++ "):
                p = raw[4:].strip()
                if p.startswith("b/"):
                    fname = p[2:]
            continue
        if raw.startswith("+"):
            line = raw[1:]
            hits = [(n, m.group(0)) for n, rx in RULES for m in [rx.search(line)] if m]
            g = GENERIC.search(line)
            if g and not is_placeholder(g.group(2)) \
                    and not lib.match_glob(fname, cfg["env"]["allowed_globs"]):
                hits.append(("generic-secret", g.group(2)))
            for rule, val in hits:
                key = (fname, lineno, rule)
                if key not in seen:
                    seen.add(key)
                    findings.append((fname, lineno, rule, val))
            lineno += 1
        elif raw.startswith(" "):
            lineno += 1
    return findings


def split_segments(cmd):
    """Split a shell command on ; & | newline outside quotes."""
    segs, cur, q, esc = [], [], None, False
    for ch in cmd:
        if esc:
            cur.append(ch); esc = False; continue
        if ch == "\\" and q != "'":
            cur.append(ch); esc = True; continue
        if q:
            cur.append(ch)
            if ch == q:
                q = None
            continue
        if ch in "'\"":
            q = ch; cur.append(ch); continue
        if ch in ";&|\n":
            segs.append("".join(cur)); cur = []
            continue
        cur.append(ch)
    segs.append("".join(cur))
    out = []
    for s in segs:
        try:
            toks = shlex.split(s)
        except ValueError:
            toks = s.split()
        if toks:
            out.append(toks)
    return out


def parse_git_ops(cmd, base_cwd):
    """Return [(subcommand, repo_dir, args)] for git commit/push invocations."""
    ops, cwd = [], base_cwd
    for toks in split_segments(cmd):
        i = 0
        while i < len(toks) and re.match(r"^\w+=", toks[i]):
            i += 1
        toks = toks[i:]
        if not toks:
            continue
        if toks[0] == "cd":
            if len(toks) > 1:
                cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(toks[1])))
            continue
        gi = next((k for k, x in enumerate(toks[:3]) if os.path.basename(x) == "git"), None)
        if gi is None:
            continue
        repo, k = cwd, gi + 1
        while k < len(toks) and toks[k].startswith("-"):
            o = toks[k]
            if o == "-C" and k + 1 < len(toks):
                repo = os.path.normpath(os.path.join(repo, toks[k + 1])); k += 2
            elif o in ("-c", "--git-dir", "--work-tree", "--namespace") and k + 1 < len(toks):
                k += 2
            else:
                k += 1
        if k < len(toks) and toks[k] in ("commit", "push"):
            ops.append((toks[k], repo, toks[k + 1:]))
    return ops


def run_git(repo, *args):
    rc, out = lib.git(repo, *args, timeout=60)
    if rc != 0:
        raise RuntimeError("git %s failed in %s" % (" ".join(args[:2]), repo))
    return out


def has_head(repo):
    return lib.git(repo, "rev-parse", "--verify", "-q", "HEAD")[0] == 0


def collect(op, repo, args):
    """Return (diff_text, file_list) for the operation."""
    if op == "commit":
        all_flag = any(a == "--all" or (re.match(r"^-[A-Za-z]+$", a) and "a" in a)
                       for a in args)
        if all_flag and has_head(repo):
            base = ["diff", "HEAD"]
        else:
            base = ["diff", "--cached"]
        diff = run_git(repo, *base, "-U0", "--no-color")
        files = run_git(repo, *base, "--name-only", "--diff-filter=ACMR")
        return diff, files.splitlines()
    if not has_head(repo):
        return "", []
    if lib.git(repo, "rev-parse", "--abbrev-ref", "@{u}")[0] == 0:
        diff = run_git(repo, "diff", "--no-color", "@{u}..HEAD")
        files = run_git(repo, "diff", "--name-only", "--diff-filter=ACMR", "@{u}..HEAD")
    else:
        diff = run_git(repo, "log", "-p", "--no-color", "HEAD", "--not", "--remotes")
        files = run_git(repo, "log", "--name-only", "--format=", "--diff-filter=ACMR",
                        "HEAD", "--not", "--remotes")
    return diff, sorted(set(files.splitlines()))


def run_gitleaks(diff):
    """Return (leaks_found, output) or None if gitleaks is unusable."""
    try:
        p = subprocess.run(["gitleaks", "stdin", "--redact", "--no-banner", "--exit-code", "2"],
                           input=diff.encode("utf-8", "replace"), stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode == 0:
        return False, ""
    if p.returncode == 2:
        return True, p.stdout.decode("utf-8", "replace")
    return None


def redact(v):
    return v[:4] + "***"


def main():
    project = lib.project_dir()
    cfg = lib.load_config(project)
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError:
        sys.stderr.write(lib.t(cfg, "bad_json") + "\n")
        return 2
    sc = cfg["secret_scan"]
    if not sc.get("enabled", True) or data.get("tool_name") != "Bash":
        return 0
    cmd = (data.get("tool_input") or {}).get("command")
    if not isinstance(cmd, str) or "git" not in cmd:
        return 0
    try:
        ops = parse_git_ops(cmd, data.get("cwd") or project)
        if not ops:
            return 0
        use_gl = sc.get("use_gitleaks", "auto")
        lines, extra = [], []
        for op, repo, args in ops:
            diff, files = collect(op, repo, args)
            for f in files:
                if f and lib.is_env_file(f, cfg):
                    extra.append(lib.t(cfg, "scan_env_file", path=f))
            if not diff.strip():
                continue
            gl = None
            if use_gl in ("auto", True) and shutil.which("gitleaks"):
                gl = run_gitleaks(diff)
            if gl is not None:
                if gl[0]:
                    extra.append("gitleaks:\n" + gl[1].strip())
                continue
            for f, ln, rule, val in scan_diff(diff, cfg):
                lines.append("  %s:%d  %s  %s" % (f, ln, rule, redact(val)))
        items = ["  " + e for e in extra] + lines
        if items:
            action = "committed" if ops[0][0] == "commit" else "pushed"
            if cfg["lang"] == "vi":
                action = "commit" if action == "committed" else "push"
            msg = lib.t(cfg, "scan_found", action=action, items="\n".join(items[:20]))
            sys.stderr.write(msg + "\n")
            return 2
        return 0
    except Exception as e:  # fail closed
        sys.stderr.write(lib.t(cfg, "scan_failed", reason=str(e)) + "\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
