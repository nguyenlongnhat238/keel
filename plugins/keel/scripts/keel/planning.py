"""The plan: what would change in every file, as a staging folder and a summary for the review."""
import copy
import importlib.util
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from . import envdocs, layout, tidy
from .generate import generate, git_path
from .merge import (MD_BLOCK, json_merge, json_left_out, json_from, json_unmerge, block_apply, three_way, _rename_content,
                    _rename_dest, _diff, _still_wanted, _ours_previously, _set_path)
from .state import load_answers, load_state, setup_dir
from .util import (SETUP_DIR, TEMPLATES, plugin_version, read_json, read_text, rel_path, sha256_file, sha256_text, write_json,
                   write_text)


class _Planner:
    """Decides what happens to each file. The staging folder gets the new content, and the alternatives the user can choose."""

    def __init__(self, root, st, staging, moved, integrated):
        self.root, self.st, self.staging, self.integrated = root, st, staging, integrated
        self.moved = moved  # {old: new}: read there, written here
        self.came_from = {new: old for old, new in moved.items()}
        self.texts = {}  # {dest: content after the plan}, as far as it is known without the user's decisions

    def change(self, o):
        """The entry of one output in `changes`."""
        dest = o["dest"]
        was = self.came_from.get(dest, dest)
        target = self.root / was
        cur = read_text(target) if target.is_file() else None
        tracked = self.st["files"].get(was)
        ch = {k: o[k] for k in ("dest", "mode", "section", "phase", "keys", "exec") if k in o}
        ch.update({"pre_sha": sha256_file(target) if target.is_file() else None, "action": None, "options": [], "default_decision": None})
        if was != dest:
            ch["moved_from"] = was
        mode = o["mode"]
        if mode == "claude_md":  # a file of the user gets a block; a file of ours stays whole
            whole = tracked.get("mode") != "block_md" if tracked else cur is None
            mode = ch["mode"] = "file" if whole else "block_md"
        new = {"once": self.once, "file": self.whole_file, "copy": self.whole_file, "block_md": self.block_md, "block": self.block,
               "json_merge": self.json}[mode](o, ch, cur, tracked, was)
        if new is not None:
            self.stage(o, ch, cur, new, mode)
        return ch

    def stage(self, o, ch, cur, new, mode):
        dest = ch["dest"]
        write_text(self.staging / "files" / dest, new)
        d = _diff(cur, new, dest)
        if d:
            write_text(self.staging / "diffs" / (dest + ".diff"), d)
            ch["diff"] = str(self.staging / "diffs" / (dest + ".diff"))
        ch["new_sha"] = sha256_text(new)
        if ch["action"] not in ("conflict", "foreign", "name_conflict"):
            self.texts[dest] = new
        if mode in ("file", "copy"):
            write_text(self.staging / "base" / dest, o["content"])

    # Each of these sets ch["action"] and returns the new text, or None when nothing is to be written.
    def once(self, o, ch, cur, tracked, was):
        ch["action"] = "create" if cur is None else "skip"
        ch["workdata"] = True
        return o["content"] if cur is None else None

    def whole_file(self, o, ch, cur, tracked, was):
        gen = o["content"]
        ch["generated_sha"] = sha256_text(gen)
        if cur is None:
            ch["action"] = "create"
            return gen
        if tracked:
            return self.known_file(ch, cur, tracked, was, gen)
        if cur == gen:
            ch["action"] = "adopt"
            return None
        return self.foreign_file(o, ch, gen)

    def known_file(self, ch, cur, tracked, was, gen):
        """keel wrote this file before."""
        if tracked.get("generated_sha") == ch["generated_sha"] or cur == gen:
            ch["action"] = "unchanged"  # nothing new from keel; user edits (if any) are kept
            return None
        if ch["pre_sha"] == tracked.get("sha256") == tracked.get("generated_sha"):
            ch["action"] = "update"
            return gen
        dest = ch["dest"]
        ch.update(action="conflict", options=["keep", "new"], default_decision="keep")
        base = read_text(setup_dir(self.root) / "base" / was)
        merged, clean = three_way(cur, base, gen) if base is not None else (None, False)
        if merged is not None:
            write_text(self.staging / "merged" / dest, merged)
            ch["merge_clean"] = clean
            ch["options"].append("merge")
            if clean and (was != dest or any(old in cur for old in self.moved)):
                ch["default_decision"] = "merge"  # their edits and the new paths: the old text names old places
                self.texts[dest] = merged
        return gen

    def foreign_file(self, o, ch, gen):
        """A file of the user stands where keel wants to write."""
        dest = ch["dest"]
        if o.get("rename_on_conflict"):
            rdest, old, new = _rename_dest(dest)
            ch.update(action="name_conflict", options=["rename", "skip", "replace"], default_decision="rename", rename_to=rdest)
            write_text(self.staging / "renamed" / rdest, _rename_content(gen, old, new))
        elif dest in self.integrated:  # its content was integrated into this very file: no question needed
            ch.update(action="foreign", default_decision="replace", integrated=True)
        else:
            ch.update(action="foreign", options=["keep", "replace"], default_decision="keep")
        return gen

    def block_md(self, o, ch, cur, tracked, was):
        body = re.sub(r"^<!-- generated-by:.*?-->\n", "", o["content"])
        new = block_apply(cur, body.rstrip("\n").split("\n"), MD_BLOCK)
        ch["action"] = "unchanged" if new == cur else "merge"
        ch["block"] = list(MD_BLOCK)
        return new

    def block(self, o, ch, cur, tracked, was):
        new = block_apply(cur, o["block"], o["markers"])
        ch["action"] = "unchanged" if new == cur else ("create" if cur is None else "merge")
        ch["block"] = list(o["markers"])
        return new

    def json(self, o, ch, cur, tracked, was):
        ours = ch["generated"] = o["json"]
        if cur is None:
            ch["action"], ch["contributions"] = "create", json_merge({}, ours)[1]
            return _pretty(ours)
        try:
            existing = json.loads(cur)
        except ValueError as e:
            ch["action"], ch["error"] = "error", f"existing file is not valid JSON: {e}"
            return None
        dest, before = ch["dest"], existing
        prev = self.st["contributions"].get(dest, []) if isinstance(self.st["contributions"].get(dest), list) else []
        base = self.st["generated"].get(dest)  # up to 0.14.0 only the contributions were recorded
        existing, prev, base = (layout.modern_hooks(layout.relocate(x, self.moved, self.root)) for x in (existing, prev, base))
        left = json_left_out(json_from(prev) if base is None else base, existing, ours)
        if left:
            ch["left_out"] = left
            ours = json_unmerge(ours, left)
            prev = [c for c in prev if not any(c["path"] == x["path"] and c["value"] == x["value"] for x in left)]
        # entries we added earlier but no longer want (template/answers changed) are withdrawn first
        wanted = json_merge({}, ours)[1]
        stale = [c for c in prev if c["op"] in ("append", "set") and not _still_wanted(c, wanted)]
        prev = [c for c in prev if c not in stale]
        merged, contrib, conflicts = json_merge(json_unmerge(existing, stale) if stale else existing, ours)
        ch["contributions"] = prev + [c for c in contrib if c not in prev]
        if stale:
            ch["withdrawn"] = stale
        ch["action"] = "unchanged" if merged == before else "merge"
        conflicts = [c for c in conflicts if not _ours_previously(prev, c)]
        if conflicts:
            ch.update(scalar_conflicts=conflicts, action="conflict_json", options=["keep", "new"], default_decision="keep")
            over = copy.deepcopy(merged)
            for c in conflicts:
                _set_path(over, c["path"], c["ours"])
            write_text(self.staging / "override" / dest, _pretty(over))
        return _pretty(merged)


def _pretty(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _fresh_dir(path):
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def plan(root, scan, out_dir=None):
    root = Path(root)
    outs, ctx = generate(root, scan)
    st = load_state(root)
    staging = _fresh_dir(Path(out_dir or tempfile.mkdtemp(prefix="keel-")))
    tidy_pv = tidy.preview(root, scan, ctx, outs, st)
    dests = {o["dest"] for o in outs}
    moved = layout.moves(root, st, dests)
    planner = _Planner(root, st, staging, moved, {x["path"] for x in tidy_pv["replaced"]})
    changes = [planner.change(o) for o in outs]
    texts = planner.texts
    post = post_actions(root, scan, ctx, tidy_pv)
    gone = layout.retired(root, st, dests, moved, "".join(texts.get(d) or read_text(root / d) or "" for d in (".claude/settings.json", ".mcp.json")))
    summary = {}
    for c in changes:
        summary[c["action"]] = summary.get(c["action"], 0) + 1
    for kind, files in (("move", moved), ("remove", gone["remove"])):
        if files:
            summary[kind] = len(files)
    result = {
        "staging": str(staging),
        "root": str(root),
        "keel_version": plugin_version(),
        "summary": summary,
        "needs_decision": [c["dest"] for c in changes if c["options"]],
        "left_out": [{"file": c["dest"], "path": ".".join(x["path"]), "value": x["value"]} for c in changes for x in c.get("left_out", [])],
        "changes": changes,
        "post_actions": post,
        "defaults_used": load_answers(root).get("defaults_used", []),
        "tidy": tidy_pv,
        "moves": _moves(root, st, ctx, dests, moved, gone, texts),
        "retired": gone,
        "env_guard_conflicts": envdocs.conflicts(root, scan),
        "legacy_carried": [{"dest": o["dest"], "from": o["carried_from"]} for o in outs if o.get("carried_from")],
        "legacy_collisions": ctx["legacy"].get("collisions", []),
    }
    write_json(staging / "changes.json", result)
    result["tidy"] = tidy.compact(tidy_pv)  # full list with hashes: staging/changes.json
    result["retired"] = dict(gone, remove=sorted(gone["remove"]))
    result["tree"] = tree_preview([c for c in changes if c["action"] not in ("unchanged", "skip")]
                                  + [{"action": "remove", "dest": d} for d in gone["remove"]]
                                  + [{"action": "move", "dest": f"{old} -> {new}"} for old, new in moved.items()])
    return result


def _moves(root, st, ctx, dests, moved, gone, texts):
    """What goes to a new place, and who still names the old one."""
    leaving = set(moved) | set(gone["remove"])
    refs = tidy.stale_references(root, leaving, tidy.emptied_dirs(root, leaving, dests), set(), texts)
    refs = [dict(r, now=moved.get(r["path"]) or ("removed" if r["path"] in leaving else layout.new_place(r["path"] + "/").rstrip("/"))) for r in refs]
    hooks = layout.git_hooks(st, [git_path(root / r["path"], f"hooks/{h}") for r in ctx["repos"] for h in layout.GIT_HOOKS])
    return {"files": moved, "setup": setup_dir(root) != root / SETUP_DIR, "references": refs, "git_hooks": hooks}


def tree_preview(changes):
    lines = []
    for c in sorted(changes, key=lambda c: c["dest"]):
        lines.append(f'{c["action"]:<14} {c["dest"]}')
    return "\n".join(lines)


# ======================================================================= status / validate
def folder_trusted(root):
    """Did the user accept Claude Code's trust dialog for exactly this folder? None when unknown. Only reads that one flag."""
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    cfg = read_json((Path(d) if d else Path.home()) / ".claude.json", None)
    projects = cfg.get("projects") if isinstance(cfg, dict) else None
    if not isinstance(projects, dict):
        return None
    keys = {str(Path(root).absolute()), str(Path(root).resolve())}
    return any(isinstance(projects.get(k), dict) and projects[k].get("hasTrustDialogAccepted") is True for k in keys)


def post_actions(root, scan, ctx, tidy_pv):
    acts = []
    root = Path(root)
    if ctx["git"]["autocommit"]:
        ident = ctx["git"]["identity"]
        m = re.match(r"^\s*(.+?)\s*<([^>]+)>\s*$", ident or "")
        for r in ctx["repos"]:
            if m:
                acts.append({"kind": "git_config", "repo": r["path"], "confirm": True,
                             "commands": [f'git -C "{r["path"]}" config --local user.name "{m.group(1)}"',
                                          f'git -C "{r["path"]}" config --local user.email "{m.group(2)}"']})
    for r in ctx["repos"]:
        base, main, own = r["git"]["base"], r["git"]["main"], r["git"]["own"]
        if base == main or not (own or ctx["git"]["strategy"] in ("master_testing", "gitflow")):
            continue
        if not r.get("has_commits") or base in (r.get("branches") or []):
            continue
        stale = "Remote branches are read from the last fetch and may be out of date; keel does not fetch: run `git fetch` first."
        upstream = (r.get("remote_branches") or {}).get(base)
        missing = f"{base} was found neither locally nor on a remote."
        if upstream:  # never branch from main: the two histories would diverge
            also = f" Also on: {', '.join(upstream[1:])}." if upstream[1:] else ""
            acts.append({"kind": "git_branch", "repo": r["path"], "confirm": True,
                         "info": f"{base} exists on the remote as {upstream[0]}, not locally.{also} {stale}",
                         "commands": [f'git -C "{r["path"]}" branch --track {base} {upstream[0]}']})
        elif own or len(ctx["repos"]) == 1:
            src = main if main in (r.get("branches") or []) else (r.get("current_branch") or "HEAD")
            acts.append({"kind": "git_branch", "repo": r["path"], "confirm": True, "info": f"{missing} {stale}",
                         "commands": [f'git -C "{r["path"]}" branch {base} {src}']})
        else:  # one of several repos: a docs or static site repo may have a single branch on purpose
            acts.append({"kind": "git_branch", "repo": r["path"],
                         "info": f"{missing} Nothing is proposed: this repo may follow another flow. If so, declare it with "
                                 f"`repos.{r['id']}.strategy` (e.g. `trunk`). {stale}"})
    if ctx["security"]["precommit"]:
        for r, name in ((r, h) for r in ctx["repos"] for h in layout.GIT_HOOKS):
            hook = git_path(root / r["path"], f"hooks/{name}")
            if hook is None:
                continue
            rel = rel_path(hook, root)
            if hook.exists():
                text = read_text(hook) or ""
                ours = layout.GIT_HOOK_MARK in text
                acts.append({"kind": "precommit", "repo": r["path"], "skip_reason": f"{rel} already exists; not overwritten"
                             if not ours else f"{rel} is keel's hook; `apply` keeps it up to date unless it was changed"})
            else:
                acts.append({"kind": "precommit", "repo": r["path"], "confirm": True,
                             "commands": [f'cp .claude/keel/hooks/git-pre-commit.sh "{rel}"', f'chmod +x "{rel}"']})
    if ctx["skill_imports"]:
        acts.append({"kind": "skill_import", "confirm": True, "info": "Copy these plugins' skills into .claude/skills/ (this project only)",
                     "commands": [f'python3 "${{CLAUDE_PLUGIN_ROOT}}/scripts/setupctl.py" --root "${{CLAUDE_PROJECT_DIR}}" skill-import {n} --yes'
                                  for n in ctx["skill_imports"]]})
    if ctx["plugins"]:
        ids = [p if "@" in p else f"{p}@claude-plugins-official" for p in ctx["plugins"]]
        acts.append({"kind": "plugins", "confirm": True,
                     "info": "These are not skills (language servers, hooks, commands), so they can only run as plugins. Project "
                             "scope: enabled in this project's .claude/settings.json only. Claude Code keeps the downloaded "
                             "files in its own cache. Restart to load them.",
                     "commands": [f"claude plugin install {p} --scope project" for p in ids],
                     "check": "claude plugin list --json"})
    if folder_trusted(root) is False:
        acts.append({"kind": "trust", "info": "This folder is not trusted in Claude Code yet, so Claude Code ignores the project's "
                     "allow rules and still asks, for keel-memory too. Trusting a parent folder does not count. The user has to do "
                     "this: open a terminal in this folder, run `claude`, choose \"Yes, I trust this folder\", then restart the "
                     "session (also when working in the VS Code extension)."})
    if ctx["tickets"]["mcp"] or ctx["workflow"]["memdb"]:
        parts = ([f"keel-memory (local SQLite, {'network only to your team database' if ctx['workflow']['team'] else 'no network'}) is already approved in .claude/settings.json: it starts by itself once the "
                  "folder is trusted, and searching and saving never ask."] if ctx["workflow"]["memdb"] else [])
        parts += (["Approve the ticket servers from .mcp.json when asked (or run /mcp) and sign in (OAuth)."] if ctx["tickets"]["mcp"] else [])
        acts.append({"kind": "mcp", "info": "Restart Claude Code. " + " ".join(parts)})
    if ctx["docs"]["cleanup_active"]:
        mode = ctx["docs"]["cleanup"]
        acts.append({"kind": "docs_cleanup", "confirm": True, "mode": mode, "dirs": ctx["docs"]["outside"],
                     "info": ("Move the original docs into .claude/docs/source/" if mode == "move" else
                              "Delete the original docs folder") + " (backed up to .claude/.backup/docs-<ts>/ first)",
                     "commands": ['python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" --root "${CLAUDE_PROJECT_DIR}" docs-cleanup --mode %s --dir %s --yes' % (mode, " ".join(ctx["docs"]["outside"]))]})
    has_db = (root / ".claude/data/history.db").is_file()
    if tidy_pv["needed"]:
        acts.append({"kind": "tidy", "auto": tidy_pv["auto"],
                     "info": "Import memories/plans/worklog/backlog into .claude/data/history.db and remove those files, plus the "
                             "documents integrated into the new ones (everything removed is copied to .claude/.backup/ first)",
                     "commands": ['python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" --root "${CLAUDE_PROJECT_DIR}" tidy --auto']})
    if not ctx["workflow"]["db"] and has_db:
        acts.append({"kind": "history_store", "confirm": True,
                     "info": "History was stored in .claude/data/history.db. Export it to markdown so it is not lost from "
                             "view (the database itself is kept)", "commands": [f'{ctx["python"]} "{root}/.claude/keel/memdb/keel_memdb.py" export'
                             if ctx["workflow"]["memdb"] else
                             f'{ctx["python"]} "${{CLAUDE_PLUGIN_ROOT}}/templates/memdb/keel_memdb.py" --project "{root}" export']})
    if ctx["workflow"]["memdb"]:
        acts.append({"kind": "memdb", "confirm": True, "info": "Build the history index now (also refreshed automatically on every search). Browse "
                     "it in the browser with /view-history",
                     "commands": [f'{ctx["python"]} .claude/keel/memdb/keel_memdb.py index']})
    if ctx["workflow"]["team"]:
        team = f'{ctx["python"]} .claude/keel/memdb/keel_team.py'
        acts.append({"kind": "team_db", "confirm": True,
                     "info": "Connect this machine to the team's PostgreSQL. First the user writes the connection as KEEL_TEAM_DB into `env` of "
                             ".claude/settings.local.json, in their own editor: never ask for the password in the chat. `init` without --install "
                             "shows an example of the value. `--install` downloads psycopg from PyPI into .claude/.cache/keel/. Entries from before "
                             "stay private: `push-existing` lists them, and only with the user's yes to that list run it with --yes",
                     "commands": [f"{team} init --install", f"{team} push-existing"]})
    if ctx["codemap"]["enabled"]:
        acts.append(_codemap_action(ctx))
    if ctx["security"]["sudo"] != "no":
        acts.append({"kind": "sudo", "mode": ctx["security"]["sudo"]})
    if ctx["git"]["token"] == "cli_auth":
        acts.append({"kind": "cli_auth", "info": "Run `! gh auth login` and/or `! glab auth login` yourself if not done"})
    return acts


def _codemap():
    spec = importlib.util.spec_from_file_location("keel_codemap", TEMPLATES / "codemap/codemap.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _codemap_action(ctx):
    cm = _codemap()
    build = f'{ctx["codemap"]["cmd"]} build'
    if cm.find_graphify():
        return {"kind": "codemap", "confirm": True, "installed": True, "commands": [build],
                "info": "Build the code map now (local, no AI calls; seconds to tens of seconds per repo)."}
    pkg = f"graphifyy=={cm.TESTED_GRAPHIFY}"  # double y: other graphify* packages on PyPI are not related
    tool = next((t for t in ("uv", "pipx") if shutil.which(t)), None)
    act = {"kind": "codemap", "confirm": True, "installed": False, "package": pkg,
           "info": "graphify is not on this machine. It installs into the user's account (not the project) in its own "
                   "environment, about 200 MB from PyPI. Until then the code map answers with a text search only."}
    if tool:
        act["commands"] = [f"uv tool install {pkg}" if tool == "uv" else f"pipx install {pkg}", build]
    else:
        act["user_steps"] = ["Install uv: https://docs.astral.sh/uv/getting-started/installation/", f"uv tool install {pkg}", build]
    return act
