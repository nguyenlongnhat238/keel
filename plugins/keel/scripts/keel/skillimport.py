"""Copy the skills of any marketplace plugin into this project's .claude/skills/ instead of installing the plugin.

Skills only. Hooks, MCP/LSP servers and commands work only as a plugin, so they are reported, never copied.
Existing skills are never overwritten. The plugin's licence travels with every copied skill.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .util import iso, read_json, read_text, sha256_file

OTHER = {"commands": "commands", "agents": "agents", "hooks": "hooks", ".mcp.json": "MCP servers", ".lsp.json": "LSP servers"}
NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]*$")


def _config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _git(*args, cwd=None):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise SystemExit(f"git {args[0]} failed: {r.stderr.strip()[-300:]}")
    return r.stdout.strip()


def _fetch(src, tmp):
    """Download a git-hosted plugin at the pinned commit. Returns (dir, url, commit)."""
    kind = src.get("source")
    url = src.get("url") or (f"https://github.com/{src['repo']}.git" if src.get("repo") else None)
    if kind not in ("url", "github", "git-subdir", "git") or not url or not re.match(r"^https://[\w./-]+$", url):
        raise SystemExit(f"cannot import from source {json.dumps(src)}: only https git sources are supported")
    ref = src.get("sha") or src.get("ref") or "HEAD"
    if not re.match(r"^[\w][\w./-]*$", ref):
        raise SystemExit(f"refused: odd git ref {ref!r}")
    d = Path(tmp) / "src"
    d.mkdir()
    _git("init", "-q", cwd=d)
    _git("fetch", "-q", "--depth", "1", url, ref, cwd=d)
    _git("checkout", "-q", "FETCH_HEAD", cwd=d)
    sub = (d / (src.get("path") or ".")).resolve()
    if d.resolve() not in [sub, *sub.parents] or not sub.is_dir():
        raise SystemExit("refused: plugin path outside its repository")
    return sub, url, _git("rev-parse", "HEAD", cwd=d)


def _resolve(name, tmp):
    plugin, _, market = name.partition("@")
    market = market or "claude-plugins-official"
    if not NAME_RE.match(plugin) or not NAME_RE.match(market):
        raise SystemExit(f"not a plugin name: {name}")
    base = _config_dir() / "plugins/marketplaces" / market
    data = read_json(base / ".claude-plugin/marketplace.json")
    if not data:
        raise SystemExit(f"marketplace {market} is not added on this machine")
    entry = next((p for p in data.get("plugins", []) if p.get("name") == plugin), None)
    if not entry:
        raise SystemExit(f"{plugin} is not in marketplace {market}")
    src = entry.get("source")
    if isinstance(src, str):
        d = (base / src).resolve()
        if base.resolve() not in [d, *d.parents] or not d.is_dir():
            raise SystemExit("refused: plugin path outside its marketplace")
        return plugin, entry, d, entry.get("homepage") or market, None
    d, url, sha = _fetch(src or {}, tmp)
    return plugin, entry, d, url, sha


def run(root, state, name, only=None, dry_run=True):
    root = Path(root)
    with tempfile.TemporaryDirectory(prefix="keel-skill-") as tmp:
        plugin, entry, src, origin, sha = _resolve(name, tmp)
        found = sorted({p.parent for p in list(src.glob("skills/*/SKILL.md")) + list(src.glob("skills/*/*/SKILL.md"))}, key=lambda p: p.name)
        found = [d for d in found if NAME_RE.match(d.name) and not d.is_symlink()]
        other = [label for f, label in OTHER.items() if (src / f).exists()]
        other += [label for k, label in (("hooks", "hooks"), ("mcpServers", "MCP servers"), ("lspServers", "LSP servers"))
                  if entry.get(k) and label not in other]
        lic = next((p for p in (src / n for n in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING")) if p.is_file()), None)
        res = {"plugin": plugin, "origin": origin, "commit": sha, "dry_run": dry_run, "skills": [], "plugin_only_parts": other,
               "license": (read_text(lic) or "").strip().splitlines()[0].strip() if lic else None}
        if not found:
            res["note"] = "no skills in this plugin: install it as a plugin at project scope instead"
            return res
        for d in found:
            files = [p for p in sorted(d.rglob("*")) if p.is_file() and not p.is_symlink()]
            dest = root / ".claude/skills" / d.name
            item = {"name": d.name, "files": len(files), "scripts": [p.relative_to(d).as_posix() for p in files if p.suffix in (".sh", ".py", ".js", ".cjs", ".mjs", ".ts")]}
            m = re.search(r"(?m)^description:\s*(.+)$", read_text(d / "SKILL.md") or "")
            item["description"] = m.group(1).strip()[:200] if m else None
            if only and d.name not in only:
                item["status"] = "not selected"
            elif dest.exists():
                item["status"] = "exists, kept"
            else:
                item["status"] = "to copy" if dry_run else "copied"
                if not dry_run:
                    written = []
                    for p in files:
                        t = dest / p.relative_to(d)
                        t.parent.mkdir(parents=True, exist_ok=True)
                        text = read_text(p) if p.suffix == ".md" else None
                        if text is not None:  # `plugin:skill` names do not exist outside the plugin
                            t.write_text(text.replace(f"{plugin}:", ""), encoding="utf-8")
                        else:
                            shutil.copyfile(p, t)
                        shutil.copymode(p, t)
                        written.append(t)
                    note = dest / "SOURCE.txt"
                    note.write_text(f"{plugin} skill `{d.name}` from {origin}" + (f" (commit {sha})" if sha else "") + "\n"
                                    f"Copied by keel; `{plugin}:` prefixes removed from skill names.\n\n"
                                    + (read_text(lic) or "" if lic else "The plugin ships no licence file.\n"), encoding="utf-8")
                    for t in written + [note]:
                        state["files"][t.relative_to(root).as_posix()] = {
                            "mode": "imported", "section": "skill-import", "phase": "agents", "keys": ["skills.import"],
                            "sha256": sha256_file(t), "imported_at": iso()}
            res["skills"].append(item)
        return res
