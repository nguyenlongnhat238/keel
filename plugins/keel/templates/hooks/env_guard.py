#!/usr/bin/env python3
"""PreToolUse hook: stop Claude from reading/modifying env and secret files.

Exit 2 (stderr shown to Claude) blocks the call. Only key names may be listed,
via the keys helper (.claude/hooks/env-keys.sh).

This lowers the risk of the usual ways of reading these files; it is not a sandbox. Variables, eval, scripts,
encodings and symlinks are not followed.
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
ENV_TOKEN = re.compile(r"(?<![\w.-])((?:[^\s'\"`;&|<>()=]*/)?(?:\.env(?:\.[\w.-]+)?|[\w.-]+\.env))(?![\w.-])")

_ROOT = r'(?:"\$\{?CLAUDE_PROJECT_DIR\}?"|"\$\{?CLAUDE_PROJECT_DIR\}?|\$\{?CLAUDE_PROJECT_DIR\}?)'
HELPER_CMD = re.compile(
    r'^\s*(?:(?:ba|z)?sh\s+)?'
    r'(?:' + _ROOT + r'/|/?(?:[\w.~-]+/)*)'
    r'\.claude/hooks/env-keys\.sh"?'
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
    extra = [os.path.normpath(p) for p in cfg.get("extra_protected_paths", [])]
    return os.path.normpath(rel) in extra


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
                    return os.path.relpath(f, cwd or self.project), judged
            base = pattern.rsplit("/", 1)[-1]
            if not found and base.startswith("."):  # nothing there, or a folder we cannot resolve: judge the pattern
                if any(lib.is_env_file(x, self.cfg) and fnmatch.fnmatchcase(x, base) for x in USUAL_NAMES):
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


# ------------------------------------------------------------------ commands
def analyse(command, guard, cwd, level):
    """(env target, (searched env file, hint), command without the parts that were judged here)."""
    env_target, search, judged = None, None, []
    segs, inner = split_shell(command)
    nested = [(a, b, command[a:b], cwd) for a, b in inner]
    dirs = [cwd]
    for seg in segs:
        dirs = dirs[:seg.depth + 1]
        dirs += [dirs[-1]] * (seg.depth + 1 - len(dirs))
        here, args = dirs[-1], seg.args
        name = os.path.basename(args[0].text) if args else ""
        stdin = seg.piped or any(w.redirect.startswith("<") for w in seg.words)
        found, hint, words = guard.search_hit(args, here, stdin)
        judged += [(w.start, w.end) for w in words]
        if found and not search:
            search = (os.path.relpath(found, guard.project), hint)
        for w in seg.words:
            if w in words or w.redirect.startswith("<<") or (name in NAMES_ONLY and not w.redirect):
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
    flat = command.replace("./", "")
    for p in cfg.get("extra_protected_paths", []):
        if os.path.normpath(p).replace("./", "") in flat:
            return p, None
    return None, search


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
            block_search(cfg, os.path.relpath(hit, project), 'glob "!*.env*"')
    elif tool == "Bash":
        c = ti.get("command")
        if isinstance(c, str):
            hit, search = bash_hit(c, Guard(cfg, project), cwd)
            if hit:
                block(cfg, hit)
            if search:
                block_search(cfg, *search)
    return 0


if __name__ == "__main__":
    sys.exit(main())
