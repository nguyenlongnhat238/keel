#!/usr/bin/env python3
"""PreToolUse hook: stop Claude from reading/modifying env and secret files.

Exit 2 (stderr shown to Claude) blocks the call. Only key names may be listed,
via the keys helper (.claude/keel/hooks/env-keys.sh).

This lowers the risk of the usual ways of reading these files; it is not a sandbox. Variables, eval, scripts,
encodings and symlinks are not followed. Text that is certainly data (a note in a heredoc, a commit message, `ls .env`) may
name these files; see mask_data.
"""
import fnmatch
import glob as globlib
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402

PATH_TOOLS = {"Read": "file_path", "Edit": "file_path", "Write": "file_path",
              "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}

# An env-file-looking token in a shell command: .env, .env.local, prod.env (with optional dir prefix)
SETTINGS_EXPORT = re.compile(r"settings_env\.py[\"']?\s+[\"']?export")  # prints values: only the line of the SessionStart hook runs it
ENV_TOKEN = re.compile(r"(?<![\w.-])((?:[^\s'\"`;&|<>()=]*/)?(?:\.env(?:\.[\w.-]+)?|[\w.-]+\.env))(?![\w.-])", re.I)

_ROOT = r'(?:"\$\{?CLAUDE_PROJECT_DIR\}?"|"\$\{?CLAUDE_PROJECT_DIR\}?|\$\{?CLAUDE_PROJECT_DIR\}?)'
HELPER_CMD = re.compile(
    r'^\s*(?:(?:ba|z)?sh\s+)?'
    r'(?:' + _ROOT + r'/|/?(?:[\w.~-]+/)*)'
    r'\.claude/keel/hooks/env-keys\.sh"?'
    r'(?:\s+"?[\w./@~+-]+"?)*\s*$')


def block_search(cfg, target, hint):
    sys.stderr.write(lib.t(cfg, "env_search_blocked", target=target, hint=hint) + "\n")
    sys.exit(2)


def block(cfg, target):
    helper = cfg["env"]["keys_helper"]
    sys.stderr.write(lib.t(cfg, "env_blocked", target=target, helper=helper) + "\n")
    sys.exit(2)


def path_blocked(path, cfg, project, cwd):
    rel = lib.rel_to_project(path, project, cwd)
    if lib.is_env_file(rel, cfg):
        return True
    extra = [os.path.normpath(p).lower() for p in cfg.get("extra_protected_paths", [])]
    return os.path.normpath(rel).lower() in extra


# ------------------------------------------------------------------ shell words
class Word:
    """One shell word: its characters with a quoted flag, and its place in the command."""

    def __init__(self, start, redirect=""):
        self.chars, self.start, self.end, self.redirect = [], start, start, redirect

    @property
    def text(self):
        return "".join(c for c, _ in self.chars)


class Segment:
    """One simple command. `piped`: its input comes from a pipe. `depth`: subshell nesting."""

    def __init__(self, depth=0, piped=False):
        self.words, self.depth, self.piped = [], depth, piped

    @property
    def args(self):
        return [w for w in self.words if not w.redirect]


def closing_paren(s, i):
    """Index of the ) that closes the ( at s[i]."""
    depth = 0
    for j in range(i, len(s)):
        depth += (s[j] == "(") - (s[j] == ")")
        if depth == 0:
            return j
    return len(s)


def split_shell(s):
    """(segments, spans of command substitutions inside double quotes). Heredoc bodies and comments are skipped."""
    segs, inner, heredocs = [Segment()], [], []
    word, redirect, depth, i, n = None, "", 0, 0, len(s)

    def end_word(at):
        nonlocal word, redirect
        if word is not None:
            word.end = at
            if word.redirect == "<<":
                heredocs.append(word.text)
            segs[-1].words.append(word)
            word, redirect = None, ""

    while i < n:
        c = s[i]
        if c in " \t\r":
            end_word(i)
            i += 1
        elif c == "\n":
            end_word(i)
            i += 1
            while heredocs:
                delim = heredocs.pop(0)
                while i < n:
                    j = s.find("\n", i)
                    j = n if j < 0 else j
                    line, i = s[i:j], j + 1
                    if line.strip("\t") == delim:
                        break
            segs.append(Segment(depth))
        elif c == "#" and word is None:
            i = s.find("\n", i)
            i = n if i < 0 else i
        elif c in ";&|()`":
            end_word(i)
            double = s[i:i + 2] in ("&&", "||")
            depth = max(0, depth + (c == "(") - (c == ")"))
            segs.append(Segment(depth, piped=c == "|" and not double))
            i += 2 if double or s[i:i + 2] == "|&" else 1
        elif c in "<>":
            if word is not None and word.text.isdigit():
                word = None
            end_word(i)
            m = re.compile(r"<<<|<<-?|>>|>\||[<>]&|[<>]").match(s, i)
            redirect = m.group().rstrip("-")
            i = m.end()
        else:
            if word is None:
                word = Word(i, redirect)
            if c == "\\":
                if s[i + 1:i + 2] not in ("", "\n"):
                    word.chars.append((s[i + 1], True))
                i += 2
            elif c == "'":
                j = s.find("'", i + 1)
                j = n if j < 0 else j
                word.chars += [(x, True) for x in s[i + 1:j]]
                i = j + 1
            elif c == '"':
                i += 1
                while i < n and s[i] != '"':
                    if s[i] == "\\" and s[i + 1:i + 2] in ("$", "`", '"', "\\", "\n"):
                        if s[i + 1] != "\n":
                            word.chars.append((s[i + 1], True))
                        i += 2
                        continue
                    j = i
                    if s.startswith("$(", i):
                        j = closing_paren(s, i + 1)
                        inner.append((i + 2, j))
                    elif s[i] == "`":
                        j = s.find("`", i + 1)
                        j = n if j < 0 else j
                        inner.append((i + 1, j))
                    word.chars += [(x, True) for x in s[i:j + 1]]
                    i = j + 1
                i += 1
            else:
                word.chars.append((c, False))
                i += 1
    end_word(n)
    return segs, inner


def expand_braces(chars):
    """a{b,c} -> ab, ac. Works on (character, quoted) pairs; quoted braces are literal."""
    depth, start, commas = 0, -1, []
    for i, (c, quoted) in enumerate(chars):
        if quoted:
            continue
        if c == "{":
            if depth == 0:
                start, commas = i, []
            depth += 1
        elif c == "," and depth == 1:
            commas.append(i)
        elif c == "}" and depth:
            depth -= 1
            if depth == 0 and commas:
                cuts = [start] + commas + [i]
                return [x for a, b in zip(cuts, cuts[1:]) for x in expand_braces(chars[:start] + chars[a + 1:b] + chars[i + 1:])][:200]
    return [chars]


def expand_vars(text, project, cwd):
    """Resolve the few variables with a known value. None when another one is left."""
    for name, val in (("CLAUDE_PROJECT_DIR", project), ("PWD", cwd)):
        if val:
            text = re.sub(r"\$(?:%s\b|\{%s\})" % (name, name), lambda m, v=val: v, text)
    return None if "$" in text or "`" in text else os.path.expanduser(text)


# ------------------------------------------------------------------ quotes and wildcards
USUAL_NAMES = (".env", ".env.local", ".env.production", ".env.development", ".env.staging", ".env.test")
NAMES_ONLY = {"ls", "echo", "printf", "stat", "du", "test", "[", "[[", "basename", "dirname", "realpath"}


class Guard:
    def __init__(self, cfg, project):
        self.cfg, self.project = cfg, project
        self.deadline = time.time() + 3

    def protected(self, path, cwd):
        return path_blocked(path, self.cfg, self.project, cwd or self.project)

    def word_hit(self, word, cwd):
        """(target or None, was it a wildcard that we could judge)."""
        judged = False
        for chars in expand_braces(word.chars):
            text = "".join(c for c, _ in chars)
            if not any(c in "*?[" and not q for c, q in chars):
                if text and not re.search(r"\s", text):
                    for part in {text, re.split("[=@]", text)[-1]}:
                        if part and lib.is_env_file(part, self.cfg):
                            return part, judged
                continue
            judged = True
            pattern = "".join("[%s]" % c if q and c in "*?[" else c for c, q in chars).replace("[^", "[!")
            path = expand_vars(pattern, self.project, cwd)
            found = []
            if path and (cwd or os.path.isabs(path)):
                found = globlib.glob(path if os.path.isabs(path) else os.path.join(globlib.escape(cwd), path))
            for f in sorted(found):
                if self.protected(f, cwd):
                    return lib.slashes(os.path.relpath(f, cwd or self.project)), judged
            base = pattern.rsplit("/", 1)[-1]
            if not found and base.startswith("."):  # nothing there, or a folder we cannot resolve: judge the pattern
                if any(lib.is_env_file(x, self.cfg) and fnmatch.fnmatchcase(x, base.lower()) for x in USUAL_NAMES):
                    return text, judged
        return None, judged

    # -------------------------------------------------------------- recursive searches
    def env_files(self, top):
        """Protected env files below a folder."""
        for d, dirs, files in os.walk(top):
            dirs[:] = [x for x in dirs if x not in (".git", "node_modules")]
            for f in files:
                if lib.is_env_file(f, self.cfg):
                    yield os.path.join(d, f)
            if time.time() > self.deadline:
                return

    def paths(self, words, cwd):
        """Existing paths named by the words. Names with unknown variables are left out."""
        out = []
        for w in words:
            for chars in expand_braces(w.chars):
                t = expand_vars("".join("[%s]" % c if q and c in "*?[" else c for c, q in chars), self.project, cwd)
                if t and (cwd or os.path.isabs(t)):
                    out += globlib.glob(t if os.path.isabs(t) else os.path.join(globlib.escape(cwd), t))
        return out

    def folders(self, words, cwd):
        return [p for p in self.paths(words, cwd) if os.path.isdir(p)] if words else [cwd] if cwd else []

    def search_hit(self, args, cwd, stdin):
        """(env file a search would print or None, hint, words that only leave files out)."""
        k = search_index(args)
        if k is None:
            return None, "", []
        name = os.path.basename(args[k].text)
        if name == "git":
            return self.git_grep(args[k + 1:], cwd)
        opts, pos = parse_options(args[k + 1:], RG_ARGS if name == "rg" else GREP_ARGS)
        flags = {o for o, _, _ in opts}
        top = pos if flags & {"e", "f", "regexp", "file"} else pos[1:]
        run = self.rg if name == "rg" else self.grep
        return run(name, opts, flags, top, cwd, stdin)

    def grep(self, name, opts, flags, top, cwd, stdin):
        rules, skip_dirs, words = [], [], []
        recursive = name == "rgrep" or bool(flags & {"r", "R", "recursive", "dereference-recursive"})
        for o, val, w in opts:
            if o in ("exclude", "include"):
                rules.append((o == "include", val))
            elif o == "exclude-dir":
                skip_dirs.append(val.rstrip("/"))
            elif o in ("d", "directories"):
                recursive = val == "recurse"
            if o.startswith("exclude"):
                words += w
        hint = "--exclude='.env*' --exclude='*.env'"

        def reads(base):
            verdict = not (rules and rules[0][0])  # GNU grep: the last matching rule wins
            for include, pat in rules:
                if fnmatch.fnmatchcase(base, pat):
                    verdict = include
            return verdict

        for w in top if rules else []:  # `grep x * --exclude=...`: the rules apply to files named by a wildcard too
            named = [f for f in self.paths([w], cwd) if os.path.isfile(f) and self.protected(f, cwd)]
            if named and not any(reads(os.path.basename(f)) for f in named):
                words.append(w)
        if not recursive or flags & {"l", "L", "c", "q", "files-with-matches", "files-without-match", "count", "quiet", "silent"}:
            return None, hint, words
        for folder in self.folders(top, cwd):
            for f in self.env_files(folder):
                parts = os.path.relpath(f, folder).split(os.sep)
                if any(fnmatch.fnmatchcase(p, d) for p in parts[:-1] for d in skip_dirs):
                    continue
                if reads(parts[-1]):
                    return f, hint, words
        return None, hint, words

    def rg(self, name, opts, flags, top, cwd, stdin):
        globs = [val for o, val, _ in opts if o in ("g", "glob", "iglob")]
        words = [x for o, val, w in opts if o in ("g", "glob", "iglob") and val.startswith("!") for x in w]
        hint = "-g '!.env*' -g '!*.env'"
        if flags & {"l", "c", "q", "files", "files-with-matches", "files-without-match", "count", "count-matches", "quiet",
                    "type-list", "t", "type"} or (not top and stdin):
            return None, hint, words
        level = sum(o in ("u", "unrestricted") for o, _, _ in opts)
        hidden = level > 1 or bool(flags & {".", "hidden"})
        no_ignore = level > 0 or bool(flags & {"no-ignore", "no-ignore-vcs"})
        for folder in self.folders(top, cwd):
            for f in self.env_files(folder):
                if rg_reads(f, folder, globs, hidden, no_ignore):
                    return f, hint, words
        return None, hint, words

    def git_grep(self, args, cwd):
        """git grep reads tracked files; let git itself resolve the pathspecs."""
        while args and args[0].text != "grep":
            if args[0].text == "-C" and len(args) > 1:
                d = expand_vars(args[1].text, self.project, cwd)
                cwd = os.path.join(cwd, d) if cwd and d else None
            args = args[2 if args[0].text in ("-C", "-c") else 1:]
        opts, pos = parse_options(args[1:], GREP_ARGS)
        flags = {o for o, _, _ in opts}
        words = [w for w in pos if re.match(r":(?:[!^]|\(exclude)", w.text)]
        hint = "-- ':!*.env' ':!*.env.*'"
        if not cwd or flags & {"l", "L", "c", "q", "files-with-matches", "name-only", "files-without-match", "count", "quiet"}:
            return None, hint, words
        rest = pos if flags & {"e", "f"} else pos[1:]
        spec = [w.text for w in rest if w in words or os.path.exists(os.path.join(cwd, w.text)) or "*" in w.text]
        which = ["-c", "-o"] if "no-index" in flags else ["-c", "-o", "--exclude-standard"] if "untracked" in flags else ["-c"]
        _, out = lib.git(cwd, "ls-files", "-z", *which, "--", *spec)
        hits = [f for f in out.split("\0") if f and lib.is_env_file(f, self.cfg)]
        return (os.path.join(cwd, hits[0]) if hits else None), hint, words


GREP_ARGS = {"A", "B", "C", "D", "d", "e", "f", "m", "exclude", "include", "exclude-dir", "exclude-from", "regexp", "file",
             "directories", "devices", "max-count", "after-context", "before-context", "context", "label"}
RG_ARGS = {"A", "B", "C", "E", "M", "T", "d", "e", "f", "g", "j", "m", "r", "t", "glob", "iglob", "regexp", "file", "type",
           "type-not", "type-add", "max-depth", "max-count", "max-columns", "max-filesize", "after-context", "before-context",
           "context", "replace", "sort", "sortr", "threads", "encoding", "engine", "ignore-file", "pre", "pre-glob", "color",
           "colors", "path-separator"}
WRAPPERS = {"command", "builtin", "exec", "time", "nice", "nohup", "env", "sudo", "xargs", "timeout", "stdbuf", "then", "do",
            "else", "if", "elif", "while", "until", "!", "{"}


def search_index(args):
    """Position of the search command in a simple command, behind wrappers such as `command` or `timeout 5`."""
    for k, w in enumerate(args):
        name = os.path.basename(w.text)
        if name in ("grep", "egrep", "fgrep", "rgrep", "rg"):
            return k
        if name == "git":
            rest = [x.text for x in args[k + 1:]]
            while rest and rest[0].startswith("-"):
                rest = rest[2 if rest[0] in ("-C", "-c") else 1:]
            return k if rest[:1] == ["grep"] else None
        if not (name in WRAPPERS or re.match(r"-|\d+[smh]?$|\w+=", w.text)):
            return None
    return None


def parse_options(args, with_value):
    """([(option, value, words)], positional words)."""
    opts, pos, i = [], [], 0
    while i < len(args):
        w, t = args[i], args[i].text
        i += 1
        if t == "--":
            pos += args[i:]
            break
        if t.startswith("--"):
            key, eq, val = t[2:].partition("=")
            words = [w]
            if not eq and key in with_value and i < len(args):
                val, words = args[i].text, [w, args[i]]
                i += 1
            opts.append((key, val, words))
        elif t.startswith("-") and len(t) > 1:
            for j, c in enumerate(t[1:], 2):
                if c not in with_value:
                    opts.append((c, "", [w]))
                    continue
                val, words = t[j:], [w]
                if not val and i < len(args):
                    val, words = args[i].text, [w, args[i]]
                    i += 1
                opts.append((c, val, words))
                break
        else:
            pos.append(w)
    return opts, pos


# ------------------------------------------------------------------ ripgrep rules (also the Grep tool)
def glob_match(pattern, rel, folders):
    """gitignore-style match of a path; `folders`: a pattern naming a parent folder counts too."""
    parts = rel.split(os.sep)
    prefixes = ["/".join(parts[:i]) for i in range(1 if folders else len(parts), len(parts) + 1)]
    for chars in expand_braces([(c, False) for c in pattern]):
        p = "".join(c for c, _ in chars).rstrip("/")
        if "/" not in p:
            if any(fnmatch.fnmatchcase(x.rsplit("/", 1)[-1], p) for x in prefixes):
                return True
        elif any(fnmatch.fnmatchcase(x, q) for x in prefixes for q in (p.lstrip("/"), p.lstrip("/").replace("**/", ""))):
            return True
    return False


def ignored(path, folder, parents):
    """Does git ignore the file? `parents=False`: rules that live above the searched folder do not count."""
    d, name = os.path.split(path)
    if not parents:
        rc, repo = lib.git(d, "rev-parse", "--show-toplevel")
        if rc != 0 or not (os.path.realpath(repo.strip()) + os.sep).startswith(os.path.realpath(folder).rstrip(os.sep) + os.sep):
            return False
    return lib.git(d, "check-ignore", "--no-index", "-q", "--", name)[0] == 0


def rg_reads(path, folder, globs, hidden, no_ignore, parents=True):
    rel = os.path.relpath(path, folder)
    verdict = None
    for g in globs:
        if glob_match(g.lstrip("!"), rel, folders=g.startswith("!")):
            verdict = not g.startswith("!")
    if verdict is None and any(not g.startswith("!") for g in globs):
        return False
    if verdict is not None:
        return verdict  # a matching glob also overrides .gitignore and the hidden-file rule
    if not hidden and any(p.startswith(".") for p in rel.split(os.sep)):
        return False
    return no_ignore or not ignored(path, folder, parents)


def grep_tool_hit(ti, guard, cwd):
    """The Grep tool prints lines only in content mode. It reads hidden files and skips git-ignored ones."""
    folder = os.path.join(cwd, ti.get("path") or ".")
    if ti.get("output_mode") != "content" or ti.get("type") or not os.path.isdir(folder):
        return None
    g = ti.get("glob") if isinstance(ti.get("glob"), str) else ""
    globs = [x for part in g.split() for x in ([part] if "{" in part else part.split(",")) if x]
    return next((f for f in guard.env_files(folder) if rg_reads(f, folder, globs, True, False, parents=False)), None)


# ------------------------------------------------------------------ text that is certainly data
# A heredoc written to a note, a commit message or `ls .env` only mentions a file. Such text is masked before the checks.
# The reader below knows a small part of the shell grammar and gives up (nothing is masked) on anything else: where it
# succeeds, the shell reads the command the same way. When in doubt, the mention stays blocked.
_SQ, _VAR = r"'[^']*'", r"\$(?:[A-Za-z]\w*|\{[A-Za-z]\w*\})"
_DQ = r'"(?:[^"\\$`]|\\[\\"$`]|%s)*"' % _VAR
_PLAIN = r"[\w./:=@%%+,~*?\[\]!^-]|%s" % _VAR
WORD_RE = re.compile(r"(?:%s|%s|%s)(?:%s|%s|%s|#)*" % (_PLAIN, _SQ, _DQ, _PLAIN, _SQ, _DQ))
MESSAGE_DOC = re.compile(r"\"\$\(cat <<(['\"]?)(\w+)\1\n")
HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(?:'(\w+)'|\"(\w+)\"|(\w+))(?=[ \t\n;|&>]|$)")
REDIRECT_RE = re.compile(r"\d?>&\d(?=[\s;|&]|$)|(\d?>>?|<)(?![<>&|(])[ \t]*")
RESERVED = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac", "select", "function", "coproc",
            "time", "!", "alias", "unalias", "hash", "eval", "exec", "source", ".", "trap", "enable", "builtin", "command", "shopt",
            "set", "setopt", "emulate"}
SHOW = {"cat", "head", "tail", "wc", "sort", "uniq"}
# with these, a file written in the same command is not executed
INERT = NAMES_ONLY | SHOW | {"tee", "cd", "mkdir", "touch", "true", "pwd", "chmod", "rm"}
GIT_INERT = {"add", "commit", "status", "diff", "log", "show", "push", "rev-parse"}
COMMIT_VALUE = {"-F", "-C", "-c", "-t", "--file", "--author", "--date", "--template", "--reuse-message", "--reedit-message", "--fixup",
                "--squash", "--cleanup", "--trailer", "--pathspec-from-file"}
KEEL_SCRIPT = re.compile(r"(?:^|/)(?:\.claude/keel/memdb/keel_memdb|scripts/setupctl)\.py$")


class Simple:
    """One simple command of the strict reader: words as (text, start, end), files it writes, spans of its heredoc bodies."""

    def __init__(self):
        self.words, self.writes, self.reads, self.bodies, self.message_docs = [], [], False, [], {}

    @property
    def name(self):
        t = self.words[0][0] if self.words else ""
        return t[t.rindex("/") + 1:] if re.match(r"/(?:usr/)?bin/\w+$", t) else t

    @property
    def git(self):
        """(sub-command, words after it), or (None, [])."""
        w = self.words[1:] if self.name == "git" else []
        while len(w) > 1 and w[0][0] == "-C":
            w = w[2:]
        return (w[0][0], w[1:]) if w else (None, [])


def unquote(raw):
    raw = re.sub(r"'([^']*)'", r"\1", raw) if '"' not in raw else raw
    return re.sub(r'"([^"\\]*)"', r"\1", raw)


def read_strict(s):
    """Pipelines ([[Simple, ...], ...]) of the whole command, or None when any part of it is outside the known grammar."""
    pipes, i, n, waiting, joined = [[Simple()]], 0, len(s), [], False
    if re.search(r"\$\{?_\b", s):
        return None

    def body(at, delim, dash):
        """(start of the closing line, position after it); None without one."""
        j = at
        while j < n:
            end = s.find("\n", j)
            end = n if end < 0 else end
            if (s[j:end].lstrip("\t") if dash else s[j:end]) == delim:
                return j, end
            j = end + 1
        return None

    while i < n:
        cur, c = pipes[-1][-1], s[i]
        if c in " \t":
            i += 1
        elif s.startswith("\\\n", i) and i and s[i - 1] in " \t":
            i += 2
        elif c == "\n":
            i += 1
            for cmd, delim, dash, literal in waiting:
                found = body(i, delim, dash)
                if not found or (not literal and re.search(r"[$`\\]", s[i:found[0]])):
                    return None
                cmd.bodies.append((i, found[0]))
                i = min(n, found[1] + 1)
            waiting = []
            if not joined:  # after | && || the command goes on in the next line
                pipes.append([Simple()])
        elif c == "#" and (i == 0 or s[i - 1] in " \t\n;|&"):
            i = s.find("\n", i)
            i = n if i < 0 else i
        elif s.startswith(("&&", "||"), i) or c in ";|":
            if not cur.words or s.startswith((";;", "|&"), i):
                return None
            joined = c != ";"
            double = s[i:i + 2] in ("&&", "||")
            pipes.append([Simple()]) if double or c == ";" else pipes[-1].append(Simple())
            i += 2 if double else 1
        elif c in "<>" or re.match(r"\d[<>]", s[i:i + 2]):
            m = HEREDOC_RE.match(s, i)
            if m:
                quoted = m.group(2) or m.group(3)
                waiting.append((cur, quoted or m.group(4), bool(m.group(1)), bool(quoted)))
                cur.reads = joined = False
                i = m.end()
                continue
            m = REDIRECT_RE.match(s, i)
            if not m:
                return None
            i = m.end()
            if m.group(1):
                w = WORD_RE.match(s, i)
                if not w or not re.match(r"[\s;|&<>]|$", s[w.end():w.end() + 1]):
                    return None
                if m.group(1) == "<":
                    cur.reads = True
                else:
                    cur.writes.append(unquote(w.group()))
                i = w.end()
        else:
            m, start = MESSAGE_DOC.match(s, i), i
            if m:
                found = body(m.end(), m.group(2), False)
                close = re.compile(r"\s*\)\"").match(s, found[1]) if found else None
                if not close or (not m.group(1) and re.search(r"[$`\\]", s[m.end():found[0]])):
                    return None
                cur.message_docs[start] = (m.end(), found[0])
                i, text = close.end(), "$("
            else:
                m = WORD_RE.match(s, i)
                if not m:
                    return None
                i, text = m.end(), unquote(m.group())
            if not re.match(r"[\s;|&<>]|$", s[i:i + 1]) or (not cur.words and (text in RESERVED or "=" in text or "$" in text[:1])):
                return None
            cur.words.append((text, start, i))
            joined = False
    return None if waiting or joined else [[c for c in p if c.words] for p in pipes]


def reads_stdin_as_data(cmd):
    """Does the command only store or show what it reads? A commit message, keel's own scripts, tee, cat."""
    args = [t for t, _, _ in cmd.words[1:]]
    sub, rest = cmd.git
    if cmd.name in SHOW:  # no file operands, long options or output options: `wc --files0-from=-`, `sort -ox`, `uniq - x`
        return not cmd.reads and all(re.match(r"-(?![A-Za-z]*[oST])[A-Za-z]+\d*$|-\d+$", a) or (a == "-" and cmd.name == "cat")
                                     or (a.isdigit() and b in ("-n", "-c") and cmd.name in ("head", "tail"))
                                     for a, b in zip(args, [""] + args))
    if cmd.name == "tee":
        return not cmd.reads and all(a in ("-a", "-i", "-ai") or not a.startswith("-") for a in args)
    if sub == "commit":
        words = [t for t, _, _ in rest]
        return "--file=-" in words or any(a in ("-F", "--file") and b == "-" for a, b in zip(words, words[1:]))
    return bool(re.match(r"python3?$", cmd.name) and args and KEEL_SCRIPT.search(args[0]))


def runs_nothing(cmd):
    return cmd.name in INERT or cmd.git[0] in GIT_INERT or (reads_stdin_as_data(cmd) and cmd.name.startswith("python"))


def targets(cmd):
    return cmd.writes + ([t for t, _, _ in cmd.words[1:] if not t.startswith("-")] if cmd.name == "tee" else [])


def plain_file(path):
    """A file whose content nothing picks up by itself: no unknown variable, device or git hook."""
    known = re.sub(r"^\$\{?(?:CLAUDE_PROJECT_DIR|PWD)\}?/", "", path)
    return path == "/dev/null" or not (re.search(r"[$*?\[`~\"'\\]", known) or re.match(r"/+(?:dev|proc)/", known)
                                       or re.search(r"(?:^|/)\.(?:git|husky|githooks)(?:/|$)", known))


def message_words(cmd):
    """Words of `git commit` and `keel_memdb.py save` that are a message or a title."""
    out, (sub, rest) = [], cmd.git
    if sub == "commit":
        k = 0
        while k < len(rest) and rest[k][0] != "--":
            t = rest[k][0]
            if t in COMMIT_VALUE:
                k += 1
            elif re.match(r"-[aqsvne]*m$|--message$", t):
                out += rest[k + 1:k + 2]
                k += 1
            elif t.startswith("--message="):
                out.append(rest[k])
            k += 1
    elif cmd.name.startswith("python") and reads_stdin_as_data(cmd):
        out = [b for a, b in zip(cmd.words, cmd.words[1:]) if a[0] == "--title"]
    return out


def mask_data(s):
    """The command with text that is certainly data replaced. Everything else, and every unclear command, stays as it is."""
    pipes = read_strict(s) if len(s) < 200_000 else None
    if not pipes:
        return s
    cmds = [c for p in pipes for c in p]
    spans, words = [], []
    written = [t for c in cmds for t in targets(c)]
    files_ok = all(plain_file(t) for t in written) and all(runs_nothing(c) for c in cmds)
    if any(c.git[0] in ("commit", "push") for c in cmds):  # their hooks may run project files
        files_ok = files_ok and all(t == "/dev/null" or t.lower().endswith((".md", ".txt", ".rst")) for t in written)
    for p in pipes:
        for k, cmd in enumerate(p):
            rest = p[k + 1:]
            if not all(reads_stdin_as_data(c) for c in rest) or (any(targets(c) for c in [cmd] + rest) and not files_ok):
                continue
            if reads_stdin_as_data(cmd):
                spans += cmd.bodies
            if cmd.name in NAMES_ONLY and not (
                    cmd.name == "du" and any(w[0].startswith("--") for w in cmd.words)  # --files0-from
                    or cmd.name == "printf" and len(cmd.words) > 1 and cmd.words[1][0].startswith("-")):  # printf -v name
                words += [w for w in cmd.words[1:] if not w[0].startswith("-")]
            for w in message_words(cmd):
                spans.append(cmd.message_docs[w[1]]) if w[1] in cmd.message_docs else words.append(w)
    for a, b in spans:
        s = s[:a] + re.sub(r"[^\n]", " ", s[a:b]) + s[b:]
    for _, a, b in words:
        s = s[:a] + "x" * (b - a) + s[b:]
    return s


# ------------------------------------------------------------------ commands
def index_only(args):
    """Words of a git call that takes files out of the index or lists their names: it reads no file and changes none."""
    words = [w.text for w in args]
    k = 1
    while k < len(words) and words[k].startswith("-"):
        k += 2 if words[k] in ("-C", "-c") else 1
    if not words or os.path.basename(words[0]) != "git" or k >= len(words) or any("$" in w or "`" in w for w in words):
        return []
    sub, rest = words[k], words[k + 1:]
    options = [w for w in rest if w.startswith("-") and w != "--"]
    fine = {"rm": {"--cached", "-r", "-f", "-q", "-rf", "--ignore-unmatch", "--quiet"}, "reset": {"-q", "--quiet"}, "restore": {"--staged", "-S", "-q", "--quiet"},
            "check-ignore": {"-v", "-q", "--no-index", "--verbose", "--quiet"}, "ls-files": {"--error-unmatch", "-c", "-o", "-i", "--exclude-standard", "--cached", "--others"}}
    needed = {"rm": {"--cached"}, "restore": {"--staged", "-S"}}
    if sub not in fine or set(options) - fine[sub] or (sub in needed and not needed[sub] & set(options)):
        return []
    return args[k + 1:]


def analyse(command, guard, cwd, level):
    """(env target, (searched env file, hint), command without the parts that were judged here)."""
    env_target, search, judged = None, None, []
    segs, inner = split_shell(command)
    nested = [(a, b, command[a:b], cwd) for a, b in inner]
    dirs = [cwd]
    for n, seg in enumerate(segs):
        dirs = dirs[:seg.depth + 1]
        dirs += [dirs[-1]] * (seg.depth + 1 - len(dirs))
        here, args = dirs[-1], seg.args
        names = [] if "`" in command or seg.depth or level or (segs[n + 1:] and segs[n + 1].piped) else index_only(args)
        judged += [(w.start, w.end) for w in names]
        name = os.path.basename(args[0].text) if args else ""
        stdin = seg.piped or any(w.redirect.startswith("<") for w in seg.words)
        found, hint, words = guard.search_hit(args, here, stdin)
        judged += [(w.start, w.end) for w in words]
        if found and not search:
            search = (lib.slashes(os.path.relpath(found, guard.project)), hint)
        for w in seg.words:
            if w in words or w in names or w.redirect.startswith("<<") or (name in NAMES_ONLY and not w.redirect):
                continue
            hit, was_glob = guard.word_hit(w, here)
            env_target = env_target or hit
            if was_glob:
                judged.append((w.start, w.end))
        if name in ("cd", "pushd"):
            to = expand_vars(args[1].text, guard.project, here) if len(args) > 1 else None
            to = os.path.join(here or "", to) if to else None
            dirs[-1] = to if to and os.path.isabs(to) and os.path.isdir(to) else None
        elif name in ("sh", "bash", "zsh", "dash") and len(args) > 2:
            k = next((i for i, w in enumerate(args) if re.match(r"-[a-z]*c$", w.text)), None)
            if k and k + 1 < len(args):
                nested.append((args[k + 1].start, args[k + 1].end, args[k + 1].text, here))
    for a, b, text, where in nested:
        if level < 4:
            e, s = bash_hit(text, guard, where, level + 1)
            env_target, search = env_target or e, search or s
            judged.append((a, b))
    for a, b in judged:
        command = command[:a] + " " * (b - a) + command[b:]
    return env_target, search, command


def bash_hit(command, guard, cwd, level=0):
    """(env file named in the command or None, (env file a search would print, hint) or None)."""
    cfg = guard.cfg
    if level == 0 and "\n" not in command and HELPER_CMD.match(command):
        return None, None
    if level == 0:
        command = mask_data(command)
    if SETTINGS_EXPORT.search(command):
        return ".claude/settings.local.json", None
    env, search, rest = cfg["env"], None, command
    try:
        target, search, rest = analyse(command, guard, cwd, level)
        if target:
            return target, None
    except Exception:  # odd syntax: the plain check below still applies
        pass
    for m in ENV_TOKEN.finditer(rest):
        tok = m.group(1)
        if lib.match_glob(tok, env["protected_globs"]) and not lib.match_glob(tok, env["allowed_globs"]):
            return tok, None
    flat = command.replace("./", "").lower()
    for p in cfg.get("extra_protected_paths", []):
        if lib.slashes(os.path.normpath(p)).replace("./", "").lower() in flat:
            return p, None
    return None, search


# ------------------------------------------------------------------ PowerShell
PS_NAMES_ONLY = {"ls", "dir", "gci", "get-childitem", "test-path", "resolve-path", "split-path", "join-path", "get-item", "gi", "echo", "write-output",
                 "write-host"}
PS_LIST = {"ls", "dir", "gci", "get-childitem"}
PS_READ = {"select-string", "sls", "get-content", "gc", "cat", "type", "findstr", "%", "foreach-object", "foreach", "import-csv", "copy-item", "cp", "copy",
           "cpi", "move-item", "mv", "move", "mi"}


def like_posix(command):
    """A PowerShell command in the words of a POSIX shell, as far as the checks here need it: ` only hides characters, \\ is /."""
    return re.sub(r"`\r?\n", " ", command).replace("`", "").replace("\\", "/")


def ps_name(word):
    return re.sub(r"\.exe$", "", os.path.basename(word.text).lower())


def ps_files(args, guard, cwd):
    """Protected files that `Get-ChildItem <args>` hands on to the next command of the pipe."""
    only, skip, tops, rest = [], [], [], list(args)
    recurse = False
    while rest:
        w = rest.pop(0).text
        o = w.lower()
        if not w.startswith("-"):
            tops.append(w)
        elif re.match(r"-(?:r|s$|depth)", o):
            recurse = True
            rest = rest[1:] if o.startswith("-d") else rest
        elif re.match(r"-(?:fi[lt]|inc)", o) and o != "-file" and rest:
            only += re.split(r"[,\s]+", rest.pop(0).text)
        elif o.startswith("-exc") and rest:
            skip += re.split(r"[,\s]+", rest.pop(0).text)
    for top in tops or ["."]:
        for folder in [top] if not re.search(r"[*?\[]", top) else [os.path.dirname(top) or "."]:
            names = only or ([os.path.basename(top)] if folder != top else [])
            path = expand_vars(folder, guard.project, cwd)
            path = os.path.join(cwd or guard.project, path) if path else cwd or guard.project
            for f in guard.env_files(path) if os.path.isdir(path) else ():
                base = os.path.basename(f).lower()
                if (recurse or os.path.dirname(f) == os.path.normpath(path)) and (not names or any(fnmatch.fnmatchcase(base, n.lower()) for n in names)) \
                        and not any(fnmatch.fnmatchcase(base, n.lower()) for n in skip):
                    return f
    return None


def powershell_hit(command, guard, cwd, level=0):
    """bash_hit for the PowerShell tool of Claude Code on Windows. Same limits: variables and scripts are not followed."""
    text = like_posix(command) if level == 0 else command
    if level == 0 and "\n" not in text and HELPER_CMD.match(text):
        return None, None
    try:
        segs, inner = split_shell(text)
    except Exception:
        return bash_hit(text, guard, cwd)
    nested = [text[a:b] for a, b in inner]
    rest, search = text, None
    for n, seg in enumerate(segs):
        args = [w for w in seg.args if w.text not in ("&", ".", "{", "}", "(", ")")]
        if not args:
            continue
        name, here = ps_name(args[0]), cwd
        then = []
        for s in segs[n + 1:]:
            if not s.piped:
                break
            then += [ps_name(w) for w in s.args]
        reads_on = bool(PS_READ & set(then))
        if name in PS_LIST and reads_on or name == "findstr" and any(w.text.lower() == "/s" for w in args):
            words = args[1:] if name in PS_LIST else []
            found = ps_files(words if words else [Plain("-r")] if name == "findstr" else [], guard, here)
            if found:
                search = search or (lib.slashes(os.path.relpath(found, guard.project)), "-Exclude '*.env*'")
        if name in PS_READ:  # here * covers names that start with a dot, quoted or not
            words = [w for w in args[1:] if not w.text.startswith("-")]
            if name in ("select-string", "sls", "findstr") and not any(re.match("-pat", w.text.lower()) for w in args):
                words = words[1:]  # the first one is what to look for
            for w in words:
                found = ps_files([w], guard, here) if re.search(r"[*?\[]", w.text) else None
                if found:
                    return lib.slashes(os.path.relpath(found, here or guard.project)), None
        quiet = args if name in PS_NAMES_ONLY and not reads_on else []
        if name == "git" and any(w.text == "commit" for w in args):
            quiet = [b for a, b in zip(args, args[1:]) if re.match(r"-[aqsvne]*m$|--message$", a.text) and "$(" not in b.text]
        for w in reversed(sorted(quiet, key=lambda w: w.start)):
            rest = rest[:w.start] + " " * (w.end - w.start) + rest[w.end:]
    for part in nested if level < 4 else []:
        hit, s = powershell_hit(part, guard, cwd, level + 1)
        if hit:
            return hit, None
        search = search or s
    hit, s = bash_hit(rest, guard, cwd, 1)
    return hit, search or s


class Plain:
    def __init__(self, text):
        self.text = text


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
    tool = data.get("tool_name")
    ti = data.get("tool_input") or {}
    cwd = data.get("cwd") or project
    if not isinstance(ti, dict):
        return 0

    if tool in PATH_TOOLS:
        p = ti.get(PATH_TOOLS[tool])
        if isinstance(p, str) and p and path_blocked(p, cfg, project, cwd):
            block(cfg, p)
    elif tool == "Grep":
        p = ti.get("path")
        if isinstance(p, str) and p and path_blocked(p, cfg, project, cwd):
            block(cfg, p)
        g = ti.get("glob")
        if isinstance(g, str) and g:
            allowed = cfg["env"]["allowed_globs"]
            if not g.startswith("!") and re.search(r"\.env(?![A-Za-z0-9_])", g) and not any(
                    fnmatch.fnmatchcase(g, a) for a in allowed):
                block(cfg, g)
        hit = grep_tool_hit(ti, Guard(cfg, project), cwd)
        if hit:
            block_search(cfg, lib.slashes(os.path.relpath(hit, project)), 'glob "!*.env*"')
    elif tool in ("Bash", "PowerShell"):
        c = ti.get("command")
        if isinstance(c, str):
            hit, search = (bash_hit if tool == "Bash" else powershell_hit)(c, Guard(cfg, project), cwd)
            if hit:
                block(cfg, hit)
            if search:
                block_search(cfg, *search)
    return 0


if __name__ == "__main__":
    sys.exit(main())
