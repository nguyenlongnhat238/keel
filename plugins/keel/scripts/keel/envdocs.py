"""Commands written in the user's own CLAUDE.md files, skills and documents that the env guard will block."""
import importlib.util
import os
import re
import sys
from pathlib import Path

from .util import TEMPLATES, is_backup_dir, read_text

SKIP_TOP = {".backup", ".cache", "data", "setup", "worktrees", "memories", "plans", "backlog"}  # history is not an instruction
DOCS = {".md", ".mdx", ".markdown", ".txt"}
SHELL_FENCE = {"", "sh", "bash", "zsh", "shell", "console", "terminal", "shell-session"}
READERS = {".", "source", "set", "export", "eval", "cat", "less", "more", "head", "tail", "grep", "egrep", "rg", "sed", "awk", "cut",
           "env", "docker", "docker-compose", "xargs", "bash", "sh", "zsh", "cp", "dotenv"}
OURS = re.compile(r"generated-by: keel")


def _guard():
    folder = str(TEMPLATES / "hooks")
    sys.path.insert(0, folder)
    try:
        spec = importlib.util.spec_from_file_location("keel_env_guard", TEMPLATES / "hooks/env_guard.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(folder)


def _commands(text):
    """(line number, command) of shell code blocks and inline code that mention an env file."""
    fence = None
    for n, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(?:```|~~~)\s*([\w-]*)", line)
        if m:
            fence = None if fence is not None else m.group(1).lower()
            continue
        for cmd in [line] if fence in SHELL_FENCE else re.findall(r"`([^`\n]+)`", line) if fence is None else []:
            cmd = re.sub(r"^\s*(?:[$>%]\s+)?", "", cmd)
            if ".env" in cmd and cmd.split()[:1] and cmd.split()[0] in READERS and len(cmd.split()) > 1:
                yield n, cmd


def _files(root, scan):
    yield from ("CLAUDE.md", "AGENTS.md", *(f"{r['path']}/CLAUDE.md" for r in scan.get("repos", []) if r["path"] != "."))
    base = Path(root) / ".claude"
    for dp, dns, fns in os.walk(base):
        dns[:] = sorted(d for d in dns if not (is_backup_dir(d, Path(dp) == base) or Path(dp) == base and d in SKIP_TOP or Path(dp) == base / "keel" and d == "setup"))
        yield from (Path(os.path.relpath(Path(dp) / f, root)).as_posix() for f in sorted(fns) if Path(f).suffix.lower() in DOCS)


def conflicts(root, scan):
    """[{file, line, env}]. The command itself is not repeated: it could hold a value."""
    root, out, guard = Path(root), [], _guard()
    cfg = guard.lib.load_config(str(root))
    for rel in dict.fromkeys(_files(root, scan)):
        p = root / rel
        text = read_text(p) if p.is_file() and not p.is_symlink() and p.stat().st_size < 1_000_000 else None
        if not text or ".env" not in text or OURS.search(text[:400]):
            continue
        for n, cmd in _commands(text):
            hit, _ = guard.bash_hit(cmd, guard.Guard(cfg, str(root)), str(root))
            if hit and not any(x["file"] == rel and x["line"] == n for x in out):
                out.append({"file": rel, "line": n, "env": hit})
    return out[:50]
