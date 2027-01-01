#!/usr/bin/env python3
"""Stops secrets and env files on their way into a repository.

Three ways in, one scan:
  PreToolUse hook (JSON on stdin)   `git commit` / `git push` in a Bash command, and files sent through an MCP server
  .git/hooks/pre-commit             the same JSON, written by git-pre-commit.sh
  --pre-push <remote> <url>         .git/hooks/pre-push, with git's list of refs on stdin

A Bash command is judged before it runs, so `git add . && git commit` is played through on a copy of the index first.
A push is judged commit by commit: what was added and removed again is sent as well. Values of the project's own env files
are looked for under any name; they are read here, compared in memory and never printed. gitleaks adds its rules when it is
installed. Exit 2 blocks; internal errors and a scan that takes too long fail closed.
"""
import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402
import settings_env  # noqa: E402

LIMIT = 50           # seconds; Claude Code gives the hook 60 and lets the command through after that
MAX_ITEMS = 20
ZERO = re.compile(r"^0+$")

# ------------------------------------------------------------------ what a secret looks like
RULES = [(n, re.compile(rx)) for n, rx in (
    ("aws-access-key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("private-key", r"-----BEGIN (?:[A-Z]+ ){0,2}PRIVATE KEY(?: BLOCK)?-----(?:\s*$|\\[nr]|\s*[A-Za-z0-9+/]{16}|[\"'`]\s*(?:\+|\\?$))"),
    ("github-token", r"gh[pousr]_[A-Za-z0-9]{36,255}"),
    ("github-pat", r"github_pat_[A-Za-z0-9_]{22,255}"),
    ("gitlab-token", r"gl(?:pat|dt|rt|cbt|ptt|ft|soat|agent|oas)-[A-Za-z0-9_-]{20,255}"),
    ("slack-token", r"xox[abeoprs]-[A-Za-z0-9-]{10,255}|xapp-\d-[A-Za-z0-9-]{10,255}"),
    ("webhook-url", r"hooks\.slack\.com/services/T\w{6,20}/B\w{6,20}/\w{16,40}|discord(?:app)?\.com/api/webhooks/\d{15,22}/[\w-]{40,100}"),
    ("google-api-key", r"AIza[0-9A-Za-z_-]{35}"),
    ("google-oauth-secret", r"GOCSPX-[0-9A-Za-z_-]{20,60}"),
    ("stripe-live-key", r"[sr]k_live_[0-9a-zA-Z]{24,255}|whsec_[0-9a-zA-Z+/=]{32,255}"),
    ("anthropic-key", r"sk-ant-[A-Za-z0-9]{3,10}-[A-Za-z0-9_-]{20,255}"),
    ("openai-key", r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{30,255}|sk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}"),
    ("huggingface-token", r"\bhf_[A-Za-z]{34,40}\b"),
    ("npm-token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("pypi-token", r"pypi-AgEI[A-Za-z0-9_-]{50,255}"),
    ("sendgrid-key", r"\bSG\.[A-Za-z0-9_-]{16,32}\.[A-Za-z0-9_-]{32,64}"),
    ("telegram-bot-token", r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b"),
    ("digitalocean-token", r"do[opr]_v1_[a-f0-9]{64}"),
    ("shopify-token", r"shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}"),
    ("atlassian-token", r"ATATT3[A-Za-z0-9_=-]{50,255}"),
    ("linear-key", r"lin_api_[A-Za-z0-9]{32,64}"),
    ("vault-token", r"\bhv[sb]\.[A-Za-z0-9_-]{24,255}"),
    ("azure-storage-key", r"AccountKey=[A-Za-z0-9+/]{80,90}={0,2}"),
    ("jwt", r"eyJ[A-Za-z0-9_-]{10,1000}\.eyJ[A-Za-z0-9_-]{8,3000}\.[A-Za-z0-9_-]{10,1000}"),
)]
WORD = (r"password|passwd|passphrase|pwd|passcode|secret|token|credentials?|api[_-]?key|access[_-]?key|private[_-]?key|encryption[_-]?key|"
        r"signing[_-]?key|auth[_-]?key|account[_-]?key|master[_-]?key|(?:db|database|mysql|pg|redis|smtp|mail|user|admin|root)_?pass(?!w|phrase|code)")
# NAME = "value", name: value, name: str = 'value', "name": "value", NAME => value
ASSIGN = re.compile(r"""(?i)(?P<word>%s)(?P<rest>[\w.\-]{0,40})["'\]]{0,2}\s{0,8}(?::\s{0,4}[A-Za-z][\w\[\]. |]{0,30}=(?!=)|:=|=>|:|=(?!=))\s{0,8}"""
                    r"""(?:"(?P<dq>[^"]{0,400})"|'(?P<sq>[^']{0,400})'|`(?P<bq>[^`]{0,400})`|(?P<raw>[^\s"'`]{1,400}))""" % WORD)
DOCKER = re.compile(r"(?i)^\s*(?:ENV|ARG)\s+(?P<pre>\w*?)(?P<word>%s)(?P<rest>\w*)\s+[\"']?(?P<raw>[^\s\"']{1,400})" % WORD)
XML = re.compile(r"(?i)<(?P<pre>[\w.-]{0,40}?)(?P<word>%s)(?P<rest>[\w.\-]{0,40})>(?P<raw>[^<>\s]{1,400})</" % WORD)
URL_LOGIN = re.compile(r"""://(?P<user>[^\s:/@"'<>`]{0,80}):(?P<val>[^\s@"'/<>`]{3,200})@(?P<host>[\w.\-]{0,100})""")
BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+(?P<val>[A-Za-z0-9+/_.=~-]{20,2000})")
# a name that ends like this holds something about a secret, not the secret
ABOUT = re.compile(r"(?:^|_)(?:url|uri|names?|types?|fields?|paths?|files?|dir|len|length|ttl|expir\w*|expires|lifetime|label|placeholder|headers?|prefix|suffix|"
                   r"regexp?|pattern|endpoint|param|algorithm|alg|counts?|limits?|size|min|max|rounds|hints?|errors?|messages?|msg|title|text|policy|"
                   r"validators?|class|classes|selector|ref|arn|version|status|format|column|route|page|required|enabled|rules?|help|description|input|"
                   r"provider|service|manager|storage|store|schema|generator|usage|budget)$")
PLACEHOLDERS = ("${", "{{", "<%", "$(", "xxx", "changeme", "change_me", "change-me", "example", "your_", "your-", "dummy", "placeholder", "***", "...",
                "redacted", "replace_me", "replace-me", "insert_")
COMMON = {"postgres", "password", "passw0rd", "localhost", "minioadmin", "rootroot", "undefined", "required", "optional", "disabled", "rabbitmq", "username"}
CODE = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte", ".go", ".java", ".kt", ".kts", ".scala", ".cs", ".php", ".rb", ".rs",
        ".swift", ".dart", ".c", ".h", ".cc", ".cpp", ".hpp", ".m", ".html", ".css", ".scss", ".sql", ".ex", ".exs", ".lua", ".groovy", ".gradle"}
# files that hold secrets by design; text files where only some do (.npmrc, *.pem, *.tfvars) are judged by their content
SECRET_FILES = (".env-*", ".env_*", ".env~", "env.production", "env.prod", "env.local", "env.staging", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx", "*.ppk",
                ".netrc", "_netrc", ".pgpass", ".git-credentials", ".htpasswd", ".vault_pass*", "credentials.json", "client_secret*.json", "master.key",
                "*.tfstate", "*.tfstate.*", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "*.aws/credentials", "*.docker/config.json")
NOT_SECRET_FILES = ("debug.keystore", "*example*", "*sample*", "*template*")


def snake(name):
    return re.sub(r"[-.]", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)).lower()


def is_placeholder(v):
    low = v.lower()
    return any(p in low for p in PLACEHOLDERS) or len(set(v)) <= 2 or low in COMMON or v[0] in "$%{<!&*" or v.startswith("--") or v.endswith("EXAMPLE")


def looks_secret(name, word, rest, val, raw, ext):
    """Is `val`, assigned to `name`, a literal secret? `raw`: it was written without quotes."""
    if rest[:1].islower() and not re.match(r"s?(?:[A-Z_.\-\d]|$)", rest) and not name.isupper():
        return False                                                          # tokenizer, secretary
    if raw:
        val = val.rstrip(",;)")
        if ext in CODE or (len(val) > 1 and any(c in val for c in "()[]{}<>") and not re.search(r"\d", val)):
            return False                                                      # a variable or a call, not a literal
        if re.search(r"^[\w.]*[(\[]|^[\w$]+(?:\??\.[A-Za-z_$?]+)+$", val):
            return False
    if len(val) < 8 or re.search(r"\s", val) or is_placeholder(val) or ABOUT.search(snake(name)):
        return False
    if re.match(r"(?i)[a-z][a-z0-9+.-]*://|[.~]{0,2}/[a-z_./-]+\d*$|/run/secrets/", val) or val.isdigit():
        return False
    if re.match(r"_*[A-Za-z]+(?:[_\-./:][A-Za-z]+)+$", val):                    # words: access_token, auth.password.label
        return bool(re.search("(?i)pass|pwd", word)) and not raw and not re.search("(?i)" + WORD, val)
    if val.isalpha() and re.sub("[^a-z]", "", val.lower()) in snake(name).replace("_", ""):
        return False
    return bool(re.search("(?i)pass|pwd", word)) or not val.isalpha() or len(val) >= 16 or not (val.islower() or val.istitle())


def scan_line(line, path, sample=False):
    """[(rule, value)] of one line of text. `sample`: an example file, where only real keys count."""
    hits = []
    for rule, rx in RULES:
        m = rx.search(line)
        if m and not m.group().endswith("EXAMPLE"):
            hits.append((rule, m.group()))
    if sample or "\ufffd" in line:
        return hits
    ext = os.path.splitext(path)[1].lower()
    low = line.lower()
    worth = any(w in low for w in ("pass", "secret", "token", "key", "pwd", "credential"))   # ten times quicker than the pattern
    found = list(ASSIGN.finditer(line)) if worth else []
    if worth and (os.path.basename(path).lower().startswith("dockerfile") or ext == ".dockerfile"):
        found += DOCKER.finditer(line)
    if worth and ext in (".xml", ".config", ".plist"):
        found += XML.finditer(line)
    for m in found:
        g = m.groupdict()
        before = g.get("pre")
        if before is None:
            before = re.search(r"[\w.\-]{0,60}$", line[max(0, m.start() - 60):m.start()]).group()
        val = next((g[k] for k in ("dq", "sq", "bq") if g.get(k) is not None), None)
        raw = val is None
        val = g["raw"] if raw else val
        if looks_secret(before + g["word"] + g["rest"], g["word"], g["rest"], val, raw, ext):
            hits.append(("generic-secret", val))
    for m in URL_LOGIN.finditer(line):
        v = m.group("val")
        if len(v) >= 6 and not is_placeholder(v) and v != m.group("user") and not re.search(r"^(?:pass|pwd|secret)|example\.", v + " " + m.group("host")):
            hits.append(("password-in-url", v))
    for m in BEARER.finditer(line):
        if re.search(r"\d", m.group("val")) and not is_placeholder(m.group("val")):
            hits.append(("authorization-header", m.group("val")))
    return hits


# ------------------------------------------------------------------ values of the project's own env files
def entropy(v):
    return -sum(n / len(v) * math.log2(n / len(v)) for n in (v.count(c) for c in set(v)))


def env_values(roots, cfg):
    """{value: (KEY, env file)} worth looking for. Settings such as a port, a name or a well-known default are left out."""
    out, seen, folders = {}, set(), 0
    skip = {".git", "node_modules", "vendor", "venv", ".venv", "dist", "build", "target", ".cache", ".backup", "__pycache__"}
    for root in roots:
        for d, dirs, files in os.walk(root):
            folders += 1
            depth = os.path.relpath(d, root).count(os.sep)
            dirs[:] = [x for x in dirs if x not in skip] if depth < 4 and folders < 4000 else []
            for f in files:
                p = os.path.join(d, f)
                if p in seen or not lib.is_env_file(f, cfg) or len(seen) > 60:
                    continue
                seen.add(p)
                try:
                    with open(p, encoding="utf-8", errors="replace") as fh:
                        text = fh.read(200000)
                except OSError:
                    continue
                for m in re.finditer(r"(?m)^[ \t]*(?:export[ \t]+)?([\w.\-]+)[ \t]*=[ \t]*(.*)$", text):
                    key, v = m.group(1), m.group(2).strip()
                    q = re.match(r"""(["'])(.*?)\1""", v)
                    v = q.group(2) if q else re.split(r"\s#", v)[0].strip()
                    login = URL_LOGIN.search(v)
                    v = login.group("val") if login else v
                    named = login or (re.search("(?i)" + WORD + r"|(?:^|_)key$", key) and not ABOUT.search(snake(key)))
                    kinds = sum(bool(re.search(rx, v)) for rx in ("[a-z]", "[A-Z]", r"\d", r"[^\w]|_"))
                    if len(v) < 8 or re.search(r"\s", v) or is_placeholder(v) or v.isdigit() or (kinds < 2 and len(v) < 16) \
                            or re.match(r"(?i)(?:dev|test|local|default|my|some)[-_]|[a-z][a-z0-9+.-]*://|[.~]{0,2}/", v):
                        continue
                    if named or (len(v) >= 16 and re.search(r"\d", v) and re.search("[A-Za-z]", v) and "@" not in v and entropy(v) >= 3.3):
                        where = (key, lib.slashes(os.path.relpath(p, root)))
                        out.setdefault(v, where)
                        out.setdefault(base64.b64encode(v.encode()).decode().rstrip("="), where)
    path = os.path.join(roots[0], ".claude", "settings.local.json") if roots else ""
    for v, key in settings_env.secrets(path).items():
        if len(v) >= 8 and not is_placeholder(v) and not v.isdigit():
            out.setdefault(v, (key, ".claude/settings.local.json"))
            out.setdefault(base64.b64encode(v.encode()).decode().rstrip("="), out[v])
    return out


# ------------------------------------------------------------------ findings
Finding = namedtuple("Finding", "path line rule shown id commit")


class Scan:
    def __init__(self, cfg, project, limit=LIMIT):
        self.cfg, self.project, self.sc = cfg, project, cfg["secret_scan"]
        self.end = time.time() + limit
        self.found, self.at, self.values, self.rx, self.added = {}, set(), {}, None, []
        self.size = 0
        self.gitleaks = self.sc.get("use_gitleaks", "auto") in ("auto", True) and shutil.which("gitleaks")

    # -------------------------------------------------------------- git
    def left(self):
        left = self.end - time.time()
        if left <= 0:
            raise RuntimeError(lib.t(self.cfg, "scan_slow"))
        return left

    def git(self, repo, *args, env=None):
        rc, out = lib.git(repo, *args, timeout=self.left(), env=env)
        self.left()
        return rc, out

    def must(self, repo, *args, env=None):
        rc, out = self.git(repo, *args, env=env)
        if rc != 0:
            raise RuntimeError("git %s failed in %s" % (" ".join(args[:2]), repo))
        return out

    def lines(self, repo, args, env=None):
        """Output of git line by line: the history of a big repository does not fit in memory."""
        p = subprocess.Popen(["git", "-C", repo] + args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dict(os.environ, **(env or {})))
        timer = threading.Timer(self.left(), p.kill)
        timer.start()
        try:
            for raw in p.stdout:                                              # only \n ends a line, not \f or U+2028
                yield raw.decode("utf-8", "replace").rstrip("\n")
        finally:
            timer.cancel()
            p.stdout.close()
            rc = p.wait()
        self.left()
        if rc != 0:
            raise RuntimeError("git %s failed in %s" % (next(a for a in args if a in ("diff", "log")), repo))

    # -------------------------------------------------------------- judging
    def look_for_env_values(self, repo):
        if self.sc.get("compare_env", True):
            roots = [self.project] + [p for _, p in lib.repo_paths(self.cfg, self.project)] + [repo]
            self.values = env_values(list(dict.fromkeys(os.path.normpath(r) for r in roots if os.path.isdir(r))), self.cfg)
            if self.values:
                self.rx = re.compile(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(sorted(map(re.escape, self.values), key=len, reverse=True)))

    def allowed(self, fid, path):
        return fid in self.sc.get("allow", []) or lib.match_glob(path, self.sc.get("allow_paths", []))

    def report(self, path, line, rule, value, shown, commit=""):
        fid = hashlib.sha256(("%s\0%s" % (path, value)).encode("utf-8", "replace")).hexdigest()[:10]
        if not self.allowed(fid, path) and (commit, path, line) not in self.at and fid not in self.found:
            if line:                                                          # one finding for a line is enough
                self.at.add((commit, path, line))
            self.found[fid] = Finding(path, line, rule, shown, fid, commit)

    def file(self, path, commit=""):
        """A file that must not go in whatever it contains."""
        env, base = lib.is_env_file(path, self.cfg), path.rsplit("/", 1)[-1]
        if env or lib.match_glob(path, SECRET_FILES) and not lib.match_glob(base.lower(), NOT_SECRET_FILES) \
                or any(("/" + path).endswith("/" + lib.slashes(os.path.normpath(p))) for p in self.cfg.get("extra_protected_paths", [])):
            self.report(path, 0, "env-file" if env else "secret-file", "", "", commit)

    def text(self, path, line, text, commit="", keys_only=False):
        if len(text) < 6:
            return
        text = text.replace("\0", "")                                         # UTF-16 reads like this
        base = path.rsplit("/", 1)[-1].lower()
        sample = keys_only or lib.match_glob(path, self.cfg["env"]["allowed_globs"]) or bool(re.search(r"env.*(?:example|sample|template|dist)|(?:example|sample|template)\.env", base))
        m = self.rx.search(text) if self.rx else None
        if m:
            key, src = self.values[m.group()]
            self.report(path, line, "env-value", m.group(), lib.t(self.cfg, "scan_env_value", name=key, file=src), commit)
        for rule, val in scan_line(text, path, sample):
            self.report(path, line, rule, val, val[:4 if len(val) >= 16 else 1] + "***", commit)
        if self.gitleaks and not keys_only and self.size < 20_000_000:
            self.size += len(text)
            self.added.append((path, line, text, commit, sample))

    # -------------------------------------------------------------- changes
    # settings and attributes of the repository must not change or hide what is compared
    FORMAT = ["-U0", "--no-color", "--no-ext-diff", "--no-textconv", "--text", "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/"]
    CONFIG = ["-c", "core.quotepath=off", "-c", "log.showSignature=false"]

    def diff(self, lines):
        """Judge the added lines of a diff. Merge commits come in the combined format, with one column for each parent."""
        path, line, columns, commit, n = "?", 0, 0, "", 0
        for raw in lines:
            n += 1
            if n % 5000 == 0:
                self.left()
            if raw.startswith("\x02"):
                commit, columns = raw[1:], 0
            elif raw.startswith("diff --"):
                path, columns = "?", 0
            elif raw.startswith("@@"):
                columns = len(raw) - len(raw.lstrip("@")) - 1
                m = re.search(r" \+(\d+)", raw)
                line = int(m.group(1)) if m else 0
            elif not columns:
                if raw.startswith("+++ "):
                    path = unquote(raw[4:].rstrip("\t"))
                    path = path[2:] if path.startswith("b/") else path
            else:
                signs = raw[:columns]
                if signs == "+" * columns:
                    self.text(path, line, raw[columns:], commit)
                if signs.strip("+ ") == "" and signs:
                    line += 1

    def staged(self, repo, env=None):
        for f in self.must(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT", env=env).split("\0"):
            if f:
                self.file(f)
        self.diff(self.lines(repo, [*self.CONFIG, "diff", "--cached", *self.FORMAT], env))

    def commits(self, repo, revs):
        """Every commit in `revs`, one by one."""
        commit = ""
        for part in self.must(repo, *self.CONFIG, "log", "-c", "--format=%x02%h", "--name-only", "-z", "--diff-filter=ACMRT", *revs, "--").split("\0"):
            part = part.lstrip("\n")
            if part.startswith("\x02"):
                commit, _, part = part[1:].partition("\n")
                part = part.lstrip("\n")
            if part:
                self.file(part, commit)
        self.diff(self.lines(repo, [*self.CONFIG, "log", "-p", "-c", "--format=%x02%h", *self.FORMAT, *revs, "--"]))
        for raw in self.lines(repo, [*self.CONFIG, "log", "--format=%x02%h%n%B", *revs, "--"]):
            if raw.startswith("\x02"):
                commit = raw[1:]
            else:
                self.text(lib.t(self.cfg, "scan_message"), 0, raw, commit, keys_only=True)

    # -------------------------------------------------------------- a commit that did not happen yet
    def play(self, repo, steps, args, new):
        """Judge what `git commit <args>` would take after the `git add`s before it, on a copy of the index. The repository, its
        index and its files stay as they are; new objects go to a temporary folder."""
        every, include, paths, sure = commit_args(args)
        if not (steps or every or paths or new):
            return self.staged(repo)
        tmp = tempfile.mkdtemp(prefix="keel-scan-")
        try:
            if new:
                env = {"GIT_DIR": os.path.join(tmp, "git"), "GIT_WORK_TREE": repo}
                self.must(repo, "init", "-q", env=env)
            else:
                index, objects = (os.path.join(repo, self.must(repo, "rev-parse", "--git-path", x).strip()) for x in ("index", "objects"))
                env = {"GIT_INDEX_FILE": os.path.join(tmp, "index"), "GIT_OBJECT_DIRECTORY": os.path.join(tmp, "objects"),
                       "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join(filter(None, [objects, os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")]))}
                os.makedirs(env["GIT_OBJECT_DIRECTORY"])
                if os.path.isfile(index):
                    shutil.copy2(index, env["GIT_INDEX_FILE"])
            for d, sub, a in steps:
                self.step(d, sub, a, env)
            if every:
                self.git(repo, "add", "-u", "--", ":/", env=env)
            if paths:
                known = sure and self.git(repo, "ls-files", "--error-unmatch", "--", *paths, env=env)[0] == 0
                if known and not include:                                     # only these files, whatever else is staged
                    self.git(repo, "read-tree", *(["HEAD"] if self.git(repo, "rev-parse", "-q", "--verify", "HEAD")[0] == 0 else ["--empty"]), env=env)
                self.add(repo, [], paths, env)
            self.staged(repo, env)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def add(self, d, options, paths, env):
        if self.git(d, "add", *options, "--", *paths, env=env)[0] == 0:
            return
        for p in paths:                                                       # one unknown path makes git add nothing at all
            if self.git(d, "add", *options, "--", p, env=env)[0] != 0 and not os.path.exists(os.path.join(d, p)):
                self.file(os.path.normpath(p).replace(os.sep, "/"))           # the command itself will create it

    def step(self, d, sub, args, env):
        options, paths, sure = split_args(args)
        letters = "".join(o[1:] for o in options if re.match(r"-[A-Za-z]+$", o))
        if sub in ("add", "stage"):
            if "n" in letters or "--dry-run" in options:
                return
            if not sure or any(o.startswith("--pathspec-from-file") for o in options):
                return self.git(d, "add", "-A", env=env)
            flags = [f for f, o in (("-A", "--all"), ("-u", "--update"), ("-f", "--force")) if f[1] in letters or o in options]
            if paths:
                self.add(d, [f for f in flags if f != "-A"], paths, env)
            elif flags or re.search("[pei]", letters) or {"--patch", "--interactive", "--edit"} & set(options):
                self.git(d, "add", *([f for f in flags if f != "-f"] or ["-u"]), env=env)
        elif sure and sub == "rm" and paths:
            self.git(d, "rm", "-q", "-r", "-f", "--cached", "--ignore-unmatch", "--", *paths, env=env)
        elif sure and paths and (sub == "restore" and ("--staged" in options or "S" in letters) or sub == "reset"):
            paths = paths[1:] if sub == "reset" and paths[0] == "HEAD" else paths
            if paths and not (sub == "reset" and "--" not in args and self.git(d, "rev-parse", "-q", "--verify", paths[0] + "^{commit}")[0] == 0):
                self.git(d, "reset", "-q", "--", *paths, env=env)             # with paths, reset changes the index only

    # -------------------------------------------------------------- a push
    def push(self, repo, args, also):
        """The commits that the remote does not have yet, of every ref that is pushed."""
        options, words, sure = split_args(args, ("-o", "--push-option", "--repo", "--receive-pack", "--exec"))
        if "--delete" in options or "-d" in options:
            return
        repos = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--repo"] + [a[7:] for a in options if a.startswith("--repo=")]
        remote, specs = (words + repos)[0] if words or repos else None, words[1:]
        config = lambda k: self.git(repo, "config", "--get", k)[1].strip()  # noqa: E731
        if not remote:
            branch = self.git(repo, "symbolic-ref", "-q", "--short", "HEAD")[1].strip()
            remote = config("branch.%s.pushRemote" % branch) or config("remote.pushDefault") or config("branch.%s.remote" % branch) or "origin"
        revs = []
        if "--mirror" in options or config("remote.%s.mirror" % remote) == "true":
            revs = ["--all"]
        if "--all" in options or "--branches" in options or not sure:
            revs += ["HEAD", "--branches"]
        if "--tags" in options:
            revs += ["--tags"] + ([] if specs or revs else ["HEAD"])
        specs = [s for s in specs if s != "tag"]
        for s in specs or ([] if revs else [x.split(":")[0] or "HEAD" for x in config("remote.%s.push" % remote).split()] or ["HEAD"]):
            src = s.lstrip("+").split(":")[0]
            if "*" in src:
                revs.append("--glob=" + src)
            elif src and self.git(repo, "rev-parse", "-q", "--verify", src + "^{commit}")[0] == 0:
                revs.append(src)
            elif src:                                                         # made by this same command, from where we are now
                revs.append("HEAD")
            elif s == ":":
                revs.append("--branches")
        if not specs and config("push.default") == "matching":
            revs.append("--branches")
        if not revs:
            return
        revs += [r for r in also if self.git(repo, "rev-parse", "-q", "--verify", r + "^{commit}")[0] == 0]
        if self.git(repo, "rev-parse", "-q", "--verify", "HEAD")[0] != 0:
            revs = [r for r in revs if r != "HEAD"]
        if revs:
            self.commits(repo, list(dict.fromkeys(revs)) + self.has(repo, remote))

    def has(self, repo, remote):
        """What the remote is known to have. Another remote does not count: a commit may be private to that one."""
        names = self.git(repo, "remote")[1].split()
        if remote not in names:
            remote = next((n for n in names if remote in self.git(repo, "remote", "get-url", "--all", n)[1].split()), None)
        return ["--not", "--remotes=" + remote] if remote else []

    # -------------------------------------------------------------- the whole command
    def command(self, cmd, cwd):
        ops = Walker(self, cwd).walk(cmd)
        if not any(o.sub in ("commit", "push") for o in ops):
            return None
        steps, moved, made, ready = {}, {}, [], False
        for op in ops:
            dirs = [op.dir] if op.dir else [p for _, p in lib.repo_paths(self.cfg, self.project) if lib.is_git_repo(p)]
            if not dirs and op.sub in ("commit", "push"):
                raise RuntimeError("unknown folder")
            for d in dirs:
                if op.sub == "init":
                    names = split_args(op.args, ("-b", "--initial-branch", "--template", "--separate-git-dir", "--object-format"))[1]
                    made.append(os.path.normpath(os.path.join(d, names[0])) if names else d)
                    continue
                rc, top = self.git(d, "rev-parse", "--show-toplevel") if os.path.isdir(d) else (1, "")
                top = top.strip() if rc == 0 else None
                new = next((m for m in made if (d + os.sep).startswith(m + os.sep) and not os.path.exists(os.path.join(m, ".git"))), None)
                key = new or top
                if op.sub in ("commit", "push") and not ready:
                    self.look_for_env_values(key or d)
                    ready = True
                if op.sub in STAGE:
                    steps.setdefault(key, []).append((d, op.sub, op.args))
                elif op.sub in MOVES:
                    moved.setdefault(key, []).extend(split_args(op.args)[1])
                elif op.sub == "commit" and "--dry-run" not in op.args:
                    if key is None:
                        self.must(d, "diff", "--cached", "--quiet")           # not a repository: say so
                    self.play(d, steps.get(key, []), op.args, bool(new))
                elif op.sub == "push" and not new:
                    if key is None:
                        self.must(d, "rev-parse", "--git-dir")
                    self.push(d, op.args, moved.get(key, []))
        if any(o.sub == "commit" for o in ops):                               # the message, and files the command writes first
            for n, line in enumerate(cmd.split("\n"), 1):
                self.text(lib.t(self.cfg, "scan_command"), n, line, keys_only=True)
        return next(o.sub for o in ops if o.sub in ("commit", "push"))

    def tool_files(self, x, path="?"):
        """Files in the input of an MCP tool: any {path, content} pair, and every other text."""
        if isinstance(x, dict):
            name = next((x[k] for k in ("path", "file_path", "filePath", "filename", "name") if isinstance(x.get(k), str)), None)
            if name and any(k in x for k in ("content", "contents", "text")):
                path = name
                self.file(path)
            for v in x.values():
                self.tool_files(v, path)
        elif isinstance(x, list):
            for v in x:
                self.tool_files(v, path)
        elif isinstance(x, str) and x != path:
            for n, line in enumerate(x.split("\n"), 1):
                self.text(path, n, line)

    # -------------------------------------------------------------- gitleaks
    def ask_gitleaks(self):
        """gitleaks reads the added lines only: a diff would also show it the secrets that a change removes."""
        if not self.gitleaks or not self.added:
            return
        fd, out = tempfile.mkstemp(suffix=".json", prefix="keel-scan-")
        os.close(fd)
        try:
            p = subprocess.run(["gitleaks", "stdin", "--redact", "--no-banner", "--exit-code", "3", "--report-format", "json", "--report-path", out],
                               input="\n".join(a[2].replace("\r", " ") for a in self.added).encode("utf-8", "replace"), stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=self.left())
            if p.returncode != 3:                                             # clean, or a version that cannot do this: our own rules ran
                return
            with open(out, encoding="utf-8") as f:
                leaks = json.load(f)
        except subprocess.TimeoutExpired:
            self.left()
            return
        except (OSError, ValueError):
            return
        finally:
            os.unlink(out)
        for k in leaks if isinstance(leaks, list) else []:
            n = k.get("StartLine")
            if isinstance(n, int) and 0 <= n < len(self.added) + 1:
                path, line, text, commit, sample = self.added[max(0, n - 1)]
                if not (sample and str(k.get("RuleID", "")).startswith("generic")):
                    self.report(path, line, "gitleaks: %s" % k.get("RuleID"), text.strip(), "", commit)

    def message(self, action):
        self.ask_gitleaks()
        items = []
        for f in self.found.values():
            where = f.path + (":%d" % f.line if f.line else "")
            what = lib.t(self.cfg, "scan_" + f.rule.replace("-", "_"), path=f.path) if f.rule in ("env-file", "secret-file") else "%s  %s  %s" % (where, f.rule, f.shown)
            items.append("  %s%s  [%s]" % (what.rstrip(), "  (commit %s)" % f.commit if f.commit else "", f.id))
        if not items:
            return None
        if len(items) > MAX_ITEMS:
            items = items[:MAX_ITEMS] + ["  … +%d" % (len(items) - MAX_ITEMS)]
        text = lib.t(self.cfg, "scan_found", action=lib.t(self.cfg, "scan_do_" + action), items="\n".join(items))
        if any(f.commit for f in self.found.values()):
            text += "\n" + lib.t(self.cfg, "scan_in_history")
        return text + "\n" + lib.t(self.cfg, "scan_allow")


def unquote(path):
    """git puts a name with special characters in quotes, C style."""
    if not (path.startswith('"') and path.endswith('"')):
        return path
    names = {"t": "\t", "n": "\n", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
    return re.sub(r"\\([0-7]{3}|.)", lambda m: chr(int(m.group(1), 8)) if len(m.group(1)) == 3 else names.get(m.group(1), m.group(1)), path[1:-1])


# ------------------------------------------------------------------ reading a shell command
STAGE = {"add", "stage", "rm", "reset", "restore"}
MOVES = {"merge", "checkout", "switch", "cherry-pick", "rebase", "pull", "am", "revert", "reset"}
PLAIN = STAGE | MOVES | {"commit", "push", "init", "status", "diff", "log", "show", "fetch", "clone", "branch", "tag", "stash", "rev-parse", "remote", "config"}
RUNNERS = {"sudo", "doas", "env", "command", "builtin", "exec", "nohup", "time", "timeout", "nice", "setsid", "stdbuf", "xargs", "find", "if", "then", "else", "elif",
           "while", "until", "do", "!", "{"}
SHELLS = {"sh", "bash", "zsh", "dash"}
UNKNOWN = "\0"       # stands for a part of a word that only the shell knows
Op = namedtuple("Op", "sub dir args")


def split_args(args, with_value=()):
    """(options, other words, is every word known)."""
    options, words, k = [], [], 0
    while k < len(args):
        a = args[k]
        if a == "--":
            words += args[k + 1:]
            break
        if a.startswith("-") and len(a) > 1:
            options.append(a)
            k += a in with_value
        else:
            words.append(a)
        k += 1
    return options, words, not any(UNKNOWN in w for w in words)


def commit_args(args):
    """(all, include, paths, is every path known) of `git commit`."""
    every, include, rest, k = False, False, [], 0
    while k < len(args):
        a = args[k]
        if a == "--":
            rest += args[k + 1:]
            break
        if a.startswith("--"):
            every |= a == "--all"
            include |= a == "--include"
            k += a in ("--message", "--file", "--author", "--date", "--reuse-message", "--reedit-message", "--template", "--cleanup", "--fixup", "--squash", "--trailer")
            if a.startswith("--pathspec-from-file"):
                every = True
        elif a.startswith("-") and len(a) > 1:
            for i, c in enumerate(a[1:], 1):
                if c in "mFCct":
                    k += i == len(a) - 1                                      # the value is the next word, or the rest of this one
                    break
                if c in "uS":
                    break
                every |= c in "ap"
                include |= c == "i"
        else:
            rest.append(a)
        k += 1
    sure = not any(UNKNOWN in p for p in rest)
    return every or not sure, include, [p for p in rest if UNKNOWN not in p], sure


class Walker:
    """The git calls of a shell command, in order, each with the folder it runs in (None: only the shell knows)."""

    def __init__(self, scan, cwd):
        import env_guard
        self.scan, self.cwd, self.sh, self.ops, self.vars = scan, cwd, env_guard, [], {}

    def value(self, text, here):
        def known(m):
            name = m.group(1) or m.group(2)
            return {"PWD": here or UNKNOWN}.get(name) or self.vars.get(name) or os.environ.get(name) or UNKNOWN
        text = re.sub(r"\$(?:(\w+)|\{(\w+)\})", known, text)
        return UNKNOWN if "$" in text or "`" in text or UNKNOWN in text else os.path.expanduser(text)

    def words(self, seg, here):
        out = []
        for w in seg.args:
            out += [self.value("".join(c for c, _ in x), here) for x in self.sh.expand_braces(w.chars)]
        return out

    def walk(self, cmd, here=False, level=0):
        here = self.cwd if here is False else here
        segs, inner = self.sh.split_shell(cmd)
        dirs = [here]
        for a, b in inner:
            if level < 4:
                self.walk(cmd[a:b], here, level + 1)
        for m in re.finditer(r"\b(?:ba|z|da)?sh\b[^\n|;&]*<<-?\s*[\"']?(\w+)[\"']?[^\n]*\n(.*?)\n\s*\1\b", cmd, re.S):
            if level < 4:
                self.walk(m.group(2), here, level + 1)
        for seg in segs:
            dirs = dirs[:seg.depth + 1]
            dirs += [dirs[-1]] * (seg.depth + 1 - len(dirs))
            self.segment(seg, dirs, level)
        return self.ops

    def segment(self, seg, dirs, level):
        here = dirs[-1]
        words, fed = self.words(seg, here), False
        while words:
            m = re.match(r"(\w+)=(.*)$", words[0], re.S)
            if m or words[0] == "export":
                if m:
                    self.vars[m.group(1)] = m.group(2)
                words = words[1:]
            elif os.path.basename(words[0]) in RUNNERS:
                fed |= os.path.basename(words[0]) in ("xargs", "find")
                k = next((i for i, w in enumerate(words[1:20], 1) if os.path.basename(w) in SHELLS | RUNNERS | {"git", "gh", "glab", "eval", "cd"} or re.match(r"\w+=", w)), None)
                words = words[k:] if k else []
            else:
                break
        if not words:
            return
        name, args = os.path.basename(words[0]), words[1:]
        if name in ("cd", "pushd"):
            to = next((a for a in args if a == "-" or not a.startswith("-")), "~")
            to = None if to in (UNKNOWN, "-") else os.path.normpath(os.path.join(here or "", os.path.expanduser(to)))
            dirs[-1] = to if to and os.path.isabs(to) else None
        elif name == "eval" and level < 4:
            self.walk(" ".join(args), here, level + 1)
        elif name in SHELLS and level < 4:
            k = next((i for i, a in enumerate(args) if re.match(r"-[a-z]*c$", a)), None)
            if k is not None and k + 1 < len(args):
                raw = next((w.text for w in seg.args if self.value(w.text, here) == args[k + 1]), args[k + 1])
                self.walk(raw, here, level + 1)
        elif name in ("gh", "glab"):                                          # these push the branch as well
            if args[:2] in (["pr", "create"], ["mr", "create"]) or (args[:2] == ["repo", "create"] and "--push" in args):
                self.ops.append(Op("push", here, []))
        elif name == "git":
            self.git(args, here, fed, level)

    def git(self, args, here, fed, level):
        k = 0
        while k < len(args) and args[k].startswith("-"):
            o, val = args[k], args[k + 1] if k + 1 < len(args) else ""
            if o in ("-C", "--work-tree") or o.startswith("--work-tree="):
                to = o.split("=", 1)[1] if "=" in o else val
                here = os.path.normpath(os.path.join(here or "", to)) if to != UNKNOWN and (here or os.path.isabs(to)) else None
            k += 2 if o in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env") else 1
        if k >= len(args):
            return
        sub, rest = args[k], args[k + 1:]
        if sub not in PLAIN and re.match(r"[\w-]+$", sub) and level < 4 and here and os.path.isdir(here):
            alias = self.scan.git(here, "config", "--get", "alias." + sub)[1].strip()
            if alias:
                quoted = " ".join("'%s'" % r.replace("'", "'\\''") for r in rest if UNKNOWN not in r)
                self.walk((alias[1:] if alias.startswith("!") else "git " + alias) + " " + quoted, here, level + 1)
        elif sub in STAGE | MOVES | {"commit", "push", "init"}:
            self.ops.append(Op(sub, here, rest + ([UNKNOWN] if fed and sub in STAGE else [])))


# ------------------------------------------------------------------ the three ways in
def pre_push(cfg, project, remote):
    """git's pre-push hook. stdin: <local ref> <local sha> <remote ref> <remote sha>."""
    repo, scan = os.getcwd(), Scan(cfg, project, 900)
    refs = [x.split() for x in sys.stdin.read().splitlines()]
    revs = [r[1] for r in refs if len(r) == 4 and not ZERO.match(r[1])]
    if not revs:
        return None
    scan.look_for_env_values(repo)
    known = ["^" + r[3] for r in refs if len(r) == 4 and not ZERO.match(r[3]) and scan.git(repo, "cat-file", "-e", r[3] + "^{commit}")[0] == 0]
    scan.commits(repo, list(dict.fromkeys(revs)) + known + scan.has(repo, remote))
    return scan.message("push")


def before_tool(cfg, project, data):
    tool, given = data.get("tool_name") or "", data.get("tool_input") or {}
    scan = Scan(cfg, project)
    if tool.startswith("mcp__"):
        scan.look_for_env_values(project)
        scan.tool_files(given)
        return scan.message("push")
    cmd = given.get("command")
    if tool not in ("Bash", "PowerShell") or not isinstance(cmd, str) or not re.search(r"\b(?:git|gh|glab)\b", cmd):
        return None
    if tool == "PowerShell":
        import env_guard
        cmd = env_guard.like_posix(cmd)
    if data.get("session_id") == "git-pre-commit":
        scan.end = time.time() + 900
    action = scan.command(cmd, data.get("cwd") or project)
    return scan.message(action) if action else None


def main():
    project = lib.project_dir()
    cfg = lib.load_config(project)
    push = sys.argv[1:2] == ["--pre-push"]
    data = {}
    if not push:
        try:
            data = json.load(sys.stdin)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except ValueError:
            sys.stderr.write(lib.t(cfg, "bad_json") + "\n")
            return 2
    if not cfg["secret_scan"].get("enabled", True):
        return 0
    try:
        text = pre_push(cfg, project, sys.argv[2] if len(sys.argv) > 2 else "") if push else before_tool(cfg, project, data)
    except Exception as e:  # fail closed
        text = lib.t(cfg, "scan_failed", reason=str(e) or type(e).__name__)
    if text:
        sys.stderr.write(text + "\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
