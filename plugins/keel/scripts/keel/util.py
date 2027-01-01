"""Shared helpers: paths, JSON I/O, hashing, time, conditions, i18n."""
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import re
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = PLUGIN_ROOT / "templates"
QUESTIONS = PLUGIN_ROOT / "questions"
PRESETS = PLUGIN_ROOT / "presets"

SETUP_DIR = ".claude/keel/setup"
BACKUP_DIR = ".claude/.backup"
WORKDATA = (".claude/memories", ".claude/plans", ".claude/backlog", ".claude/WORKLOG.md", ".claude/settings.local.json", ".claude/data",
            ".claude/export")


BACKUP_NAME = re.compile(r"(?:^\.?claude[._-](?:bak|bk|backups?|old)|\.(?:bak|bk|backups?))(?:[._-]?\d[\w.-]*)?$", re.I)
BACKUP_TOP = re.compile(r"^(?:backups?|bak|bk)(?:[._-]?\d[\w.-]*)?$", re.I)


def is_backup_dir(name, top):
    """A folder in .claude/ with copies of older files: `backups/` (only directly in .claude/, `top`: deeper down it can be a
    document about backups), and `docs.bak`, `claude.bk-<date>` anywhere."""
    return bool(BACKUP_NAME.search(name) or top and BACKUP_TOP.match(name))


def plugin_version():
    data = read_json(PLUGIN_ROOT / ".claude-plugin" / "plugin.json", {})
    return data.get("version", "0.0.0")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as e:
        raise SystemExit(f"invalid JSON in {path}: {e}")


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def read_text(path, default=None):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError):
        return default
    except UnicodeDecodeError:
        return default


def rel_path(path, base):
    """`path` below `base`, with / on every system: it goes into JSON, rules and messages."""
    return Path(os.path.relpath(path, base)).as_posix()


def norm_path(path):
    """Without `.` and `..`, and with / on every system."""
    return Path(os.path.normpath(path)).as_posix()


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data):
    if b"\r\n" in data and b"\0" not in data:  # git checks text files out with CRLF on Windows: not an edit
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    try:
        return sha256_bytes(Path(path).read_bytes())
    except FileNotFoundError:
        return None


def now():
    return _dt.datetime.now()


def ts_compact():
    return now().strftime("%Y-%m-%d_%H%M%S")


def new_backup(root):
    """Name of a backup folder that does not exist yet: two writes within one second must not share one, or the second
    manifest replaces the first."""
    ts = name = ts_compact()
    n = 2
    while (Path(root) / BACKUP_DIR / name).exists():
        name, n = f"{ts}-{n}", n + 1
    return name


def iso():
    return now().isoformat(timespec="seconds")


def vtuple(v):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", str(v or "0"))[:3])


def slug_id(name):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")
    return s or "root"


def utf8_streams():
    """Input and output in UTF-8 with plain line ends; Windows would use an old code page."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors=s.errors, newline=None if s is sys.stdin else "\n")


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- lookups
def get_path(ctx, path, default=None):
    """Resolve 'a.b.c'. For the 'a.' namespace (flat answers) try the whole remainder as one key first."""
    if path is None:
        return default
    if path.startswith("a.") and isinstance(ctx.get("_flat"), dict):
        key = path[2:]
        if key in ctx["_flat"]:
            return ctx["_flat"][key]
    cur = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return default
    return cur


def unflatten(flat):
    out = {}
    for key, val in flat.items():
        cur = out
        parts = key.split(".")
        for p in parts[:-1]:
            nxt = cur.get(p)
            if not isinstance(nxt, dict):
                nxt = {}
                cur[p] = nxt
            cur = nxt
        cur[parts[-1]] = val
    return out


def truthy(v):
    if isinstance(v, str):
        return v.strip().lower() not in ("", "no", "none", "false", "0", "later", "off")
    return bool(v)


def eval_clause(ctx, clause):
    if isinstance(clause, dict) and "any" in clause:
        return any(eval_when(ctx, c if isinstance(c, list) and c and isinstance(c[0], list) else [c]) for c in clause["any"])
    path, op = clause[0], clause[1]
    expected = clause[2] if len(clause) > 2 else None
    val = get_path(ctx, path)
    if op == "truthy":
        return truthy(val)
    if op == "falsy":
        return not truthy(val)
    if op == "==":
        return val == expected
    if op == "!=":
        return val != expected
    if op == "in":
        return val in (expected or [])
    if op == "not_in":
        return val not in (expected or [])
    if op == "contains":
        return isinstance(val, (list, tuple, str)) and expected in val
    if op == "not_contains":
        return not (isinstance(val, (list, tuple, str)) and expected in val)
    if op == "gt":
        try:
            return float(val or 0) > float(expected)
        except (TypeError, ValueError):
            return False
    raise ValueError(f"unknown op {op}")


def eval_when(ctx, when):
    if not when:
        return True
    return all(eval_clause(ctx, c) for c in when)


def L(obj, lang):
    """Pick a localized string from {'vi':..,'en':..} or return as-is."""
    if isinstance(obj, dict) and ("vi" in obj or "en" in obj):
        return obj.get(lang) or obj.get("en") or obj.get("vi") or ""
    return obj


def match_any(name, globs):
    return any(fnmatch.fnmatch(name, g) for g in globs)
