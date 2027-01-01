"""Copy the skills of any marketplace plugin into this project's .claude/skills/ instead of installing the plugin.

Skills only. Hooks, MCP/LSP servers and commands work only as a plugin, so they are reported, never copied.
Existing skills are never overwritten. The plugin's licence travels with every copied skill.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .state import load_state, setup_dir
from .util import BACKUP_DIR, iso, new_backup, read_json, read_text, rel_path, sha256_file, write_json

OTHER = {"commands": "commands", "agents": "agents", "hooks": "hooks", ".mcp.json": "MCP servers", ".lsp.json": "LSP servers"}
SCRIPTS = (".sh", ".py", ".js", ".cjs", ".mjs", ".ts")
NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]*$")


def _config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _git(*args, cwd=None):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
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


def _licence(src):
    return next((p for p in (src / n for n in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING")) if p.is_file()), None)


def _skill_dirs(src):
    found = sorted({p.parent for p in list(src.glob("skills/*/SKILL.md")) + list(src.glob("skills/*/*/SKILL.md"))}, key=lambda p: p.name)
    return [d for d in found if NAME_RE.match(d.name) and not d.is_symlink()]


def _render(d, plugin, origin, sha, lic):
    """{relative path: (bytes, mode)} of a skill as it lands in the project."""
    out = {}
    for p in sorted(d.rglob("*")):
        if p.is_file() and not p.is_symlink():
            data = p.read_bytes()
            if p.suffix == ".md":  # `plugin:skill` names do not exist outside the plugin
                data = data.replace(f"{plugin}:".encode(), b"")
            out[p.relative_to(d).as_posix()] = (data, p.stat().st_mode & 0o777)
    out["SOURCE.txt"] = ((f"{plugin} skill `{d.name}` from {origin}" + (f" (commit {sha})" if sha else "") + "\n"
                          f"Copied by keel; `{plugin}:` prefixes removed from skill names.\n\n"
                          + (read_text(lic) or "" if lic else "The plugin ships no licence file.\n")).encode(), 0o644)
    return out


def _write(root, state, dest, files, name):
    for rel, (data, mode) in files.items():
        t = dest / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(data)
        t.chmod(mode)
        state["files"][t.relative_to(root).as_posix()] = {
            "mode": "imported", "section": "skill-import", "phase": "agents", "keys": ["skills.import"],
            "sha256": sha256_file(t), "imported_at": iso(), "plugin": name}


def _source(root, skill):
    """(plugin, commit) from the note keel leaves in every imported skill."""
    m = re.match(r"(\S+) skill `[^`]+` from \S+(?: \(commit ([0-9a-f]+)\))?", read_text(root / ".claude/skills" / skill / "SOURCE.txt") or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def _imported_skills(root, state):
    """{plugin as the user named it: {skill: {relative path: record}}}"""
    out = {}
    for dest, rec in state["files"].items():
        m = re.match(r"\.claude/skills/([^/]+)/(.+)$", dest)
        if rec.get("mode") == "imported" and m:
            name = rec.get("plugin") or _source(root, m.group(1))[0]  # imports before 0.13.1 did not record it
            if name:
                out.setdefault(name, {}).setdefault(m.group(1), {})[m.group(2)] = rec
    return out


def _backup(root, todo):
    """The skills as they are and keel's record of them, in the form /keel:setup-reset --restore takes back."""
    ts, created = new_backup(root), []
    keep = [rel_path(setup_dir(root) / "state.json", root)]
    for skill, recs, files in todo:
        base = f".claude/skills/{skill}/"
        keep += [base + r for r in recs]
        created += [base + r for r in files if r not in recs]
    for rel in keep:
        dst = root / BACKUP_DIR / ts / "files" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dst)
    write_json(root / BACKUP_DIR / ts / "manifest.json", {"kind": "skills", "ts": ts, "created": created})
    return f"{BACKUP_DIR}/{ts}"


def imported(root):
    return sorted(_imported_skills(Path(root), load_state(root)))


def update(root, state, name, dry_run=True):
    """Bring the imported skills of one plugin to the version its marketplace has now. A skill the user edited is left alone."""
    root = Path(root)
    mine = _imported_skills(root, state).get(name)
    if not mine:
        raise SystemExit(f"no skills were imported from {name}")
    with tempfile.TemporaryDirectory(prefix="keel-skill-") as tmp:
        plugin, _, src, origin, sha = _resolve(name, tmp)
        dirs, lic = {d.name: d for d in _skill_dirs(src)}, _licence(src)
        res = {"plugin": name, "from": next((c for c in (_source(root, s)[1] for s in sorted(mine)) if c), None), "to": sha, "dry_run": dry_run, "skills": []}
        todo = []
        for skill, recs in sorted(mine.items()):
            dest, item = root / ".claude/skills" / skill, {"name": skill}
            res["skills"].append(item)
            if skill not in dirs:
                item["status"] = "gone from the plugin, kept"
                continue
            files = _render(dirs[skill], plugin, origin, sha, lic)
            now = {rel: hashlib.sha256(data).hexdigest() for rel, (data, _) in files.items()}
            changed = [r for r in sorted(set(now) | set(recs)) if r != "SOURCE.txt" and now.get(r) != (recs.get(r) or {}).get("sha256")]
            edited = [r for r, rec in sorted(recs.items()) if sha256_file(dest / r) != rec.get("sha256")]
            edited += [r for r in sorted(now) if r not in recs and (dest / r).exists()]
            if not changed:
                item["status"] = "current"
            elif edited:
                item.update(status="edited here, kept", edited=edited, changed_upstream=changed)
            else:
                item.update(status="to update" if dry_run else "updated", files=changed)
                item["scripts"] = [r for r in changed if r.endswith(SCRIPTS)]
                if not dry_run:
                    todo.append((skill, recs, files))
        if todo:
            res["backup"] = _backup(root, todo)
        for skill, recs, files in todo:
            dest = root / ".claude/skills" / skill
            for r in set(recs) - set(files):
                (dest / r).unlink()
                del state["files"][f".claude/skills/{skill}/{r}"]
            _write(root, state, dest, files, name)
        return res


def run(root, state, name, only=None, dry_run=True):
    root = Path(root)
    with tempfile.TemporaryDirectory(prefix="keel-skill-") as tmp:
        plugin, entry, src, origin, sha = _resolve(name, tmp)
        found = _skill_dirs(src)
        other = [label for f, label in OTHER.items() if (src / f).exists()]
        other += [label for k, label in (("hooks", "hooks"), ("mcpServers", "MCP servers"), ("lspServers", "LSP servers"))
                  if entry.get(k) and label not in other]
        lic = _licence(src)
        res = {"plugin": plugin, "origin": origin, "commit": sha, "dry_run": dry_run, "skills": [], "plugin_only_parts": other,
               "license": (read_text(lic) or "").strip().splitlines()[0].strip() if lic else None}
        if not found:
            res["note"] = "no skills in this plugin: install it as a plugin at project scope instead"
            return res
        for d in found:
            files = [p for p in sorted(d.rglob("*")) if p.is_file() and not p.is_symlink()]
            dest = root / ".claude/skills" / d.name
            item = {"name": d.name, "files": len(files), "scripts": [p.relative_to(d).as_posix() for p in files if p.name.endswith(SCRIPTS)]}
            m = re.search(r"(?m)^description:\s*(.+)$", read_text(d / "SKILL.md") or "")
            item["description"] = m.group(1).strip()[:200] if m else None
            if only and d.name not in only:
                item["status"] = "not selected"
            elif dest.exists():
                item["status"] = "exists, kept"
            else:
                item["status"] = "to copy" if dry_run else "copied"
                if not dry_run:
                    _write(root, state, dest, _render(d, plugin, origin, sha, lic), name)
            res["skills"].append(item)
        return res
