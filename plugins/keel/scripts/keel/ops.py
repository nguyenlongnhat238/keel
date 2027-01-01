"""plan / apply / reset / restore / status / validate."""
import copy
import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import envdocs, experts, facts, layout, legacy, tidy
from .context import build_context, stack_permissions
from .engine import render
from .state import OLD_SETUP_DIR, load_answers, load_state, save_state, setup_dir, state_exists
from .util import (BACKUP_DIR, SETUP_DIR, TEMPLATES, WORKDATA, eval_when, iso, plugin_version, read_json, read_text, rel_path,
                   sha256_file, sha256_text, new_backup, ts_compact, write_json, write_text)

HEADER_RE = re.compile(r"generated-by: keel")
MD_BLOCK = ("<!-- keel:start -->", "<!-- keel:end -->")
IGN_BLOCK = ("# >>> keel (managed, do not edit inside)", "# <<< keel")
KNOWN_SETTINGS = {"$schema", "permissions", "hooks", "env", "attribution", "includeCoAuthoredBy", "model",
                  "enabledPlugins", "extraKnownMarketplaces", "statusLine", "outputStyle", "cleanupPeriodDays",
                  "enableAllProjectMcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers", "apiKeyHelper",
                  "forceLoginMethod", "spinnerTipsEnabled", "theme", "autoMode", "modelSettings", "disableAllHooks",
                  "alwaysThinkingEnabled", "sandbox", "awsAuthRefresh", "language", "effort"}
AGENT_MODELS = {"opus", "sonnet", "haiku", "fable", "inherit"}
SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{22,}"),
    re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"sk_live_[0-9a-zA-Z]{24,}"),
]


# ======================================================================= rendering
def header_for(dest, section):
    return f"generated-by: keel v{plugin_version()}, section: {section}"


def add_header(content, dest, section):
    h = header_for(dest, section)
    name = os.path.basename(dest)
    if name.endswith(".md"):
        line = f"<!-- {h} -->\n"
        if content.startswith("---\n"):
            end = content.find("\n---\n", 4)
            if end != -1:
                cut = end + 5
                return content[:cut] + line + content[cut:]
        return line + content
    if name.endswith(".html"):
        return content.replace("\n", f"\n<!-- {h} -->\n", 1)
    if name.endswith((".py", ".sh")):
        if content.startswith("#!"):
            nl = content.find("\n") + 1
            return content[:nl] + f"# {h}\n" + content[nl:]
        return f"# {h}\n" + content
    if name.endswith(".json") or name == ".gitkeep":
        return content
    return f"# {h}\n" + content


def load_manifest():
    return read_json(TEMPLATES / "manifest.json")


def _dest(entry, ctx):
    return render(entry["dest"], ctx).strip() if "{{" in entry["dest"] else entry["dest"]


def _keys(entry, item):
    if not item:
        return entry.get("keys", [])
    return [k.replace("{id}", item.get("id", "")) for k in entry.get("keys", [])]


def generate(root, scan):
    """Return list of desired outputs: dicts with dest, mode, content|json, meta."""
    answers = load_answers(root)
    ctx = build_context(scan, answers)
    ctx["facts"] = facts.collect(root, scan)
    ctx.update(experts.build(ctx))
    manifest = load_manifest()
    outs = []
    for entry in manifest["files"]:
        items = [None]
        if entry.get("each"):
            items = ctx.get(entry["each"]) or []
        for item in items:
            c = dict(ctx)
            if item is not None:
                c["r"] = item
            if not eval_when(c, entry.get("when")):
                continue
            meta = {"section": entry["section"], "phase": entry["phase"], "keys": _keys(entry, item),
                    "rename_on_conflict": entry.get("rename_on_conflict", False), "exec": entry.get("exec", False)}
            if entry["mode"] == "generated":
                outs += _generated(entry["generated"], root, scan, ctx, meta)
                continue
            dest = _dest(entry, c)
            src = TEMPLATES / entry["src"].replace("{lang}", ctx["lang"])
            raw = read_text(src)
            if raw is None:
                raise SystemExit(f"template missing: {src}")
            if entry["mode"] == "copy":
                content = raw
            else:
                content = render(raw, c)
            if entry["mode"] != "once":
                content = add_header(content, dest, entry["section"])
            outs.append(dict(meta, dest=dest, mode=entry["mode"], content=content))
    outs += _vendor_outputs(ctx)
    outs += _carry_outputs(root, scan, ctx, outs)
    return outs, ctx


def _vendor_outputs(ctx):
    """Third-party skills copied into the project's own .claude/skills/ (with their licence notices)."""
    packs = ctx["vendor"]["packs"]
    if not packs:
        return []
    meta = {"section": "vendor", "phase": "agents", "keys": ["vendor.mattpocock", "vendor.motion", "plugins.selected"]}
    outs, notices = [], []
    for pack in packs:
        base = TEMPLATES / "vendor" / pack["name"]
        for name in pack["skills"]:
            for f in sorted((base / name).rglob("*")):
                if f.is_file():
                    dest = f".claude/skills/{f.relative_to(base).as_posix()}"
                    text = read_text(f)
                    # a skill folder must stay whole, so a clash is answered with keep/replace per file, not a rename
                    outs.append(dict(meta, dest=dest, mode="copy", exec=f.suffix == ".sh", rename_on_conflict=False,
                                     content=add_header(text, dest, "vendor") if f.suffix == ".md" else text))
        v = read_json(base / "VENDOR.json")
        notices.append(f"## {pack['name']}\n\nFrom {v['repo']} (commit {v['commit'][:12]}), {v['copyright']}, under the "
                       f"{v['license']} License" + (f". Changes: {v['changes']}" if v.get("changes") else "") + ":\n\n"
                       + "".join(f"- `{s}`\n" for s in pack["skills"]) + "\n```\n" + read_text(base / "LICENSE").strip("\n") + "\n```\n")
    outs.append(dict(meta, dest=".claude/THIRD-PARTY-NOTICES.md", mode="file", exec=False, rename_on_conflict=False,
                     content="# Third-party notices\n\nSkills in `.claude/skills/` that come from other projects.\n\n" + "\n".join(notices)))
    return outs


def _carry_outputs(root, scan, ctx, outs):
    """Files carried verbatim from an old setup (backup dir). keel's own file wins on a name clash, except WORKLOG."""
    lg = ctx["legacy"]
    cats = [c for c in lg["carry"] if c in legacy.CARRY]
    gone = set(load_state(root).get("tidied") or {})  # integrated or imported earlier: must not come back
    ctx["legacy"]["collisions"] = []
    if not cats:
        return []
    by_dest = {o["dest"]: o for o in outs}
    carried = []
    for src, dest, cat in legacy.carry_files(root, (scan.get("legacy") or {}).get("sources", []), cats):
        text = read_text(src)
        if text is None or dest in gone:
            continue
        if cat == "workdata" and ctx["workflow"]["db"] and not dest.startswith(".claude/decisions/"):
            continue  # database mode: `tidy` imports the old history instead of copying files
        if dest in by_dest:
            if dest == ".claude/WORKLOG.md":  # the old log *is* the history: keep it instead of the empty template
                outs.remove(by_dest[dest])
            else:
                ctx["legacy"]["collisions"].append({"dest": dest, "src": rel_path(src, root)})
                continue
        carried.append({"dest": dest, "mode": "once", "content": text, "section": "legacy", "phase": "legacy",
                        "keys": ["legacy.carry"], "rename_on_conflict": False, "exec": False, "carried_from":
                        rel_path(src, root), "workdata": cat == "workdata"})
    return carried


# ----------------------------------------------------------------------- generated
def _hook_cmd(ctx, script):
    return layout.hook_command(script)


def build_settings(scan, ctx):
    vals = ctx["_flat"]
    bundles = vals.get("security.bundles")
    if bundles is None:
        bundles = ["read", "build_test", "git_write", "deps_docker"]
    allow, ask, deny = [], [], []
    if "read" in bundles:
        allow += ["Bash(git status)", "Bash(git status *)", "Bash(git diff *)", "Bash(git diff)", "Bash(git log *)",
                  "Bash(git show *)", "Bash(git branch)", "Bash(git branch --list *)", "Bash(git rev-parse *)",
                  "Bash(git remote -v)", "Bash(git fetch *)", "Bash(ls *)", "Bash(pwd)"]
    allow.append("Bash(.claude/keel/hooks/env-keys.sh *)")
    if ctx["workflow"]["memdb"]:
        # saving writes only to the local history: .claude/data/history.db, or markdown in the history folders
        allow += [f"mcp__keel-memory__memory_{t}" for t in ("search", "get", "stats", "save", "update")]
        allow += [f'Bash({ctx["python"]} .claude/keel/memdb/keel_memdb.py *)']
    if ctx["workflow"]["team"]:  # init, push-existing and withdraw are asked: they install something or change what others can read
        allow += [f'Bash({ctx["python"]} .claude/keel/memdb/keel_team.py {c})' for c in ("status", "sync")]
    if ctx["codemap"]["enabled"]:  # reads code, writes only its own cache in .claude/.cache/codemap
        allow += [f'Bash({ctx["codemap"]["cmd"]} *)']
    if "permissions" in ctx["legacy"]["carry"]:  # deny > ask > allow, so keel's ask/deny still win over old allows
        l_allow, l_ask, l_deny = legacy.legacy_permissions(scan.get("root"), (scan.get("legacy") or {}).get("sources", []))
        allow += [r for r in l_allow if not re.search(r"\.env|settings\.local|sudo|git push", r)]
        ask += l_ask
        deny += l_deny
    s_allow, s_ask = stack_permissions(scan, ctx)
    if "build_test" in bundles:
        allow += s_allow
        if ctx["docker"]["enabled"]:  # tests often run in a container. What must be asked there is the user's rule (Q25, Other)
            allow += ["Bash(docker exec *)", "Bash(docker compose exec *)"]
    if "deps_docker" in bundles:
        ask += s_ask + ["Bash(rm -rf *)", "Bash(rm -r *)"]
        if ctx["docker"]["enabled"]:
            allow += ["Bash(docker compose ps *)", "Bash(docker compose logs *)", "Bash(docker ps *)"]
            # `config` prints values interpolated from .env. Ask wins over allow, so --quiet/--services are asked too
            ask += ["Bash(docker compose config)", "Bash(docker compose config *)", "Bash(docker compose up *)",
                    "Bash(docker compose down *)", "Bash(docker compose run *)", "Bash(docker rm *)",
                    "Bash(docker volume rm *)", "Bash(docker system prune *)"]
    if "git_write" in bundles:
        ask += ["Bash(git merge *)", "Bash(git rebase *)", "Bash(git reset --hard *)", "Bash(git branch -D *)",
                "Bash(git tag *)", "Bash(gh pr merge *)", "Bash(glab mr merge *)"]
    # always confirmed, whatever the bundles say
    ask += ["Bash(git push *)", "Bash(gh pr create *)", "Bash(glab mr create *)", "Bash(sudo *)",
            "Bash(printenv *)", "Bash(printenv)", "Bash(env)"]
    if ctx["git"]["autocommit"]:
        allow += ["Bash(git add *)", "Bash(git commit *)"]
    else:
        ask += ["Bash(git commit *)"]
    deny += ["Read(./**/.env)", "Read(./**/.env.local)", "Read(./**/.env.*.local)", "Read(./**/.env.production)",
             "Read(./**/.env.development)", "Read(./**/.env.staging)", "Read(./**/.env.test)",
             "Read(./.claude/settings.local.json)", "Edit(./**/.env)", "Edit(./**/.env.local)"]
    if ctx["security"]["env_strict"]:
        deny.append("Read(./**/.env.*)")
    for line in (vals.get("security.custom_rules") or "").splitlines():
        m = re.match(r"^\s*(allow|ask|deny)\s+(\S.*\S)\s*$", line)
        if m:
            {"allow": allow, "ask": ask, "deny": deny}[m.group(1)].append(m.group(2))

    if scan.get("windows"):  # the PowerShell tool has rules of its own
        ask += [r.replace("Bash(", "PowerShell(", 1) for r in ask if re.match(r"Bash\((?:git|gh|glab) ", r)]

    def dedupe(xs):
        return list(dict.fromkeys(xs))

    history = [{"matcher": "mcp__keel-memory__memory_(search|get|stats|save|update)",  # plan mode goes neither by permissions.allow nor,
                # for the tools that write, by PreToolUse: there only PermissionRequest answers
                "hooks": [{"type": "command", "command": _hook_cmd(ctx, "memory_allow.py"), "timeout": 10}]}]
    hooks = {
        "PreToolUse": [
            {"matcher": "Read|Grep|Glob|Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell",
             "hooks": [{"type": "command", "command": _hook_cmd(ctx, "env_guard.py")}]},
            {"matcher": "Bash|PowerShell",
             "hooks": [{"type": "command", "command": _hook_cmd(ctx, "secret_scan.py"), "timeout": 60}]},
            {"matcher": "mcp__.*__(push_files|create_or_update_files?|create_commit|commit_files|create_file|update_file|upload_file|(create|update)_gist)",
             "hooks": [{"type": "command", "command": _hook_cmd(ctx, "secret_scan.py"), "timeout": 60}]},
        ] + (history if ctx["workflow"]["memdb"] else [])
    }
    if ctx["workflow"]["memdb"]:
        hooks["PermissionRequest"] = copy.deepcopy(history)
    # fields of JSON values in `env` of settings.local.json: variables for commands, masked in their output
    fields = {"hooks": [{"type": "command", "command": _hook_cmd(ctx, "settings_env.py"), "timeout": 10}]}
    hooks["PostToolUse"] = [dict({"matcher": "Bash|PowerShell"}, **fields)]
    start = [n for n in ("session_start", "update_notice") if ctx["workflow"][n]]
    hooks["SessionStart"] = [fields] + [{"hooks": [{"type": "command", "command": _hook_cmd(ctx, f"{n}.py")}]} for n in start]
    if ctx["workflow"]["ticket_context"] or ctx["workflow"]["memdb"]:  # memdb: also recalls history by topic
        hooks["UserPromptSubmit"] = [{"hooks": [{"type": "command", "command": _hook_cmd(ctx, "ticket_context.py"),
                                                 "timeout": 10}]}]
    if ctx["workflow"]["stop_reminder"]:
        hooks["Stop"] = [{"hooks": [{"type": "command", "command": _hook_cmd(ctx, "stop_reminder.py")}]}]
    settings = {
        "$schema": "https://json.schemastore.org/claude-code-settings.json",
        "permissions": {"allow": dedupe(allow), "ask": dedupe(ask), "deny": dedupe(deny)},
        "hooks": hooks,
    }
    if ctx["agents"]["enabled"]:
        # the built-in Explore and Plan agents run on the session's model; explorer and planner replace them
        settings["env"] = {"CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS": "1"}
    if ctx["workflow"]["memdb"]:
        # our own local server: approved for this project, so history search works without a question (needs folder trust)
        settings["enabledMcpjsonServers"] = ["keel-memory"]
    if ctx["security"]["no_ai"]:
        settings["attribution"] = {"commit": "", "pr": ""}
    if ctx["plugins"]:
        settings["enabledPlugins"] = {p: True for p in ctx["plugins"]}
    return settings


def build_mcp(scan, ctx):
    servers = {}
    add = ctx["tickets"]["mcp"]  # "already connected" and "no" add nothing; keel-memory does not depend on this answer
    plats = ctx["tickets"]["platforms"] if add else []
    other = (ctx["tickets"]["other"] or "").lower() if add else ""
    gitlab_host = next((r["remote_host"] for r in scan.get("repos", []) if r.get("remote_kind") == "gitlab"), "gitlab.com")
    if "jira" in plats:
        servers["atlassian"] = {"type": "http", "url": "https://mcp.atlassian.com/v2/mcp"}
    if "gitlab" in plats:
        servers["gitlab"] = {"type": "http", "url": f"https://{gitlab_host}/api/v4/mcp"}
    if "github" in plats:
        servers["github"] = {"type": "http", "url": "https://api.githubcopilot.com/mcp",
                             "headers": {"Authorization": "Bearer ${GITHUB_PAT}"}}
    if "linear" in plats:
        servers["linear"] = {"type": "http", "url": "https://mcp.linear.app/mcp"}
    if "trello" in other:
        servers["trello"] = {"type": "http", "url": "https://mcp.trello.com/v1"}
    if ctx["workflow"]["memdb"]:
        py = ctx["python"].split()
        # alwaysLoad: its few tools are in the prompt from the start instead of hidden behind tool search
        servers["keel-memory"] = {"type": "stdio", "command": py[0], "alwaysLoad": True,
                                  "args": py[1:] + ["${CLAUDE_PROJECT_DIR:-.}/.claude/keel/memdb/keel_memdb.py", "serve"]
                                  + (["--store", "db"] if ctx["workflow"]["db"] else [])}
    return {"mcpServers": servers} if servers else None


def build_hooks_config(scan, ctx):
    hdb = ".claude/data/history.db" if ctx["workflow"]["db"] else ""
    repos = [r["path"] for r in scan.get("repos", [])] or ["."]
    allowed = [] if ctx["security"]["env_strict"] else [".env.example", ".env.sample", ".env.template",
                                                         ".env.*.example", ".env.dist"]
    return {
        "lang": ctx["lang"],
        "repos": repos,
        "env": {"protected_globs": [".env", ".env.*", "*.env"], "allowed_globs": allowed,
                "keys_helper": ".claude/keel/hooks/env-keys.sh"},
        "extra_protected_paths": [".claude/settings.local.json"],
        "secret_scan": {"enabled": True, "use_gitleaks": "auto"},
        "session_start": {"enabled": ctx["workflow"]["session_start"], "memories_dir": ".claude/memories",
                          "worklog": ".claude/WORKLOG.md", "max_memories": 3, "history_db": hdb},
        "stop_reminder": {"enabled": ctx["workflow"]["stop_reminder"], "worklog": ".claude/WORKLOG.md",
                          "memories_dir": ".claude/memories", "history_db": hdb, "mcp_save": ctx["workflow"]["memdb"]},
        "ticket_context": {"enabled": ctx["workflow"]["ticket_context"], "prefixes": _ticket_prefixes(scan, ctx)},
        "history_recall": {"enabled": ctx["workflow"]["memdb"]},
        "update_notice": {"enabled": ctx["workflow"]["update_notice"]},
    }


def _ticket_prefixes(scan, ctx):
    """Project ticket keys (e.g. LMS) from git history + ticket details, so 'UTF-8' is never taken for a ticket."""
    keys = list((scan.get("git_detected") or {}).get("ticket_prefixes") or [])
    keys += re.findall(r"\b([A-Z][A-Z0-9]{1,9})-(?:\d+|<|\*|N\b|123)", ctx["tickets"].get("details") or "")
    return list(dict.fromkeys(keys))


def build_settings_local(scan, ctx):
    env = {}
    if ctx["git"]["token"] == "local_skeleton":
        kinds = scan.get("remote_kinds") or []
        if "gitlab" in kinds or not kinds:
            env["GITLAB_TOKEN"] = ""
        if "github" in kinds or not kinds:
            env["GITHUB_TOKEN"] = ""
    if ctx["security"]["sudo"] == "askpass":
        env["SUDO_ASKPASS"] = ""
    if "github" in ctx["tickets"]["platforms"] and ctx["tickets"]["mcp"]:
        env["GITHUB_PAT"] = ""
    return {"env": env} if env else None


def git_path(repo_dir, rel):
    try:
        r = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "--git-path", rel], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=10)
        if r.returncode == 0:
            p = Path(r.stdout.strip())
            return p if p.is_absolute() else Path(repo_dir) / p
    except (OSError, subprocess.SubprocessError):
        pass
    g = Path(repo_dir) / ".git"
    return g / rel if g.is_dir() else None


def build_ignore(root, scan, ctx):
    """Return list of (dest_relpath, lines) for managed ignore blocks."""
    out = []
    root = Path(root)
    docs = ctx["docs_dir"]
    if scan.get("root_is_git"):
        if ctx["security"]["hide_claude"]:
            lines = [".claude/", "CLAUDE.md", ".mcp.json"]
            if docs == "claude-docs":
                lines.append("claude-docs/")
            p = git_path(root, "info/exclude")
            if p:
                out.append((rel_path(p, root), lines))
        else:
            lines = [".claude/settings.local.json", ".claude/.backup/", ".claude/.cache/"]
            if ctx["workflow"]["memdb"]:
                lines += [".claude/data/", ".claude/export/"]
            if docs == "claude-docs":
                lines.append("claude-docs/")
            out.append((".gitignore", lines))
    if ctx["security"]["no_ai"] and ctx["_flat"].get("repos.claude_md") == "yes":
        for r in ctx["repos"]:
            if r["is_root"]:
                continue
            p = git_path(root / r["path"], "info/exclude")
            if p:
                out.append((rel_path(p, root), ["CLAUDE.md", ".claude/"]))
    return out


def _generated(kind, root, scan, ctx, meta):
    def js(d):
        return json.dumps(d, ensure_ascii=False, indent=2) + "\n"

    if kind == "settings":
        return [dict(meta, dest=".claude/settings.json", mode="json_merge", json=build_settings(scan, ctx))]
    if kind == "mcp":
        d = build_mcp(scan, ctx)
        if not d and (Path(root) / ".mcp.json").is_file() and load_state(root)["contributions"].get(".mcp.json"):
            d = {"mcpServers": {}}  # nothing wanted any more: let the merge withdraw what keel added earlier
        return [dict(meta, dest=".mcp.json", mode="json_merge", json=d)] if d else []
    if kind == "hooks_config":
        return [dict(meta, dest=".claude/keel/hooks/keel-hooks.json", mode="file", content=js(build_hooks_config(scan, ctx)))]
    if kind == "settings_local":
        d = build_settings_local(scan, ctx)
        return [dict(meta, dest=".claude/settings.local.json", mode="once", content=js(d))] if d else []
    if kind == "ignore":
        return [dict(meta, dest=dest, mode="block", block=lines, markers=IGN_BLOCK) for dest, lines in build_ignore(root, scan, ctx)]
    raise SystemExit(f"unknown generated kind {kind}")


# ======================================================================= merging
def json_merge(existing, ours):
    """Additive merge. Returns (merged, contributions, scalar_conflicts)."""
    merged = copy.deepcopy(existing)
    contrib, conflicts = [], []

    def walk(dst, src, path):
        for k, v in src.items():
            p = path + [k]
            if k not in dst and isinstance(v, dict):
                dst[k] = {}  # record leaves, not whole subtrees, so they can be withdrawn precisely
            elif k not in dst and isinstance(v, list):
                dst[k] = []
            if k not in dst:
                dst[k] = copy.deepcopy(v)
                contrib.append({"op": "set", "path": p, "value": v})
            elif isinstance(dst[k], dict) and isinstance(v, dict):
                walk(dst[k], v, p)
            elif isinstance(dst[k], list) and isinstance(v, list):
                for item in v:
                    if item not in dst[k]:
                        dst[k].append(copy.deepcopy(item))
                        contrib.append({"op": "append", "path": p, "value": item})
            elif dst[k] != v:
                conflicts.append({"path": p, "existing": dst[k], "ours": v})

    walk(merged, ours, [])
    return merged, contrib, conflicts


HOOK_SCRIPT = re.compile(r"[\w.-]+\.(?:py|sh|js)\b")


def json_left_out(base, existing, ours):
    """Parts of `ours` (as contributions) that keel had written before (`base`) and that are gone from the file: the user
    removed, moved or changed them, so a merge must not bring them back. What `base` does not have is new and is added."""
    out = []

    def scripts(entries):
        return {s for e in entries for s in HOOK_SCRIPT.findall(json.dumps(e)) if isinstance(e, dict)} - {"run.sh"}  # starts all of them

    def walk(b, e, o, path):
        for k, v in o.items():
            p = path + [k]
            if k not in b:
                continue
            if isinstance(v, dict):
                if k not in e:  # all of it, also a key that is new: a part of a removed server is of no use
                    out.extend(dict(c, path=p + c["path"]) for c in json_merge({}, v)[1])
                elif isinstance(b[k], dict) and isinstance(e[k], dict):
                    walk(b[k], e[k], v, p)
            elif isinstance(v, list):
                was, have = b[k] if isinstance(b[k], list) else [], e.get(k, [])
                if not isinstance(have, list):
                    continue
                # a hook that a new version writes differently is not new: its script tells
                gone = scripts(was) - scripts(have) if path[:1] == ["hooks"] else set()
                out.extend({"op": "append", "path": p, "value": x} for x in v
                           if x not in have and (x in was or scripts([x]) & gone))
            elif k not in e:
                out.append({"op": "set", "path": p, "value": v})

    walk(base, existing, ours, [])
    return out


def json_from(contribs):
    """The JSON that these contributions make up."""
    data = {}
    for c in contribs:
        cur = data
        for k in c["path"][:-1]:
            cur = cur.setdefault(k, {}) if isinstance(cur, dict) else {}
        if not isinstance(cur, dict):
            continue
        if c["op"] == "append":
            cur.setdefault(c["path"][-1], []).append(c["value"])
        else:
            cur[c["path"][-1]] = copy.deepcopy(c["value"])
    return data


def json_unmerge(data, contribs):
    data = copy.deepcopy(data)

    def parent(path):
        cur = data
        for k in path[:-1]:
            if not isinstance(cur, dict) or k not in cur:
                return None
            cur = cur[k]
        return cur

    for c in reversed(contribs):
        par = parent(c["path"])
        if par is None or not isinstance(par, dict):
            continue
        key = c["path"][-1]
        if c["op"] == "append" and isinstance(par.get(key), list):
            if c["value"] in par[key]:
                par[key].remove(c["value"])
            if not par[key]:
                par.pop(key, None)
        elif c["op"] in ("set", "override") and key in par:
            if c["op"] == "override":
                par[key] = c.get("previous")
            elif par[key] == c["value"]:
                par.pop(key)
    # prune empty dicts
    def prune(d):
        for k in list(d.keys()):
            if isinstance(d[k], dict):
                prune(d[k])
                if not d[k]:
                    d.pop(k)
    prune(data)
    return data


def block_apply(text, lines, markers):
    start, end = markers
    body = start + "\n" + "\n".join(lines) + "\n" + end + "\n"
    text = text or ""
    pat = re.compile(re.escape(start) + r".*?" + re.escape(end) + r"\n?", re.S)
    if pat.search(text):
        return pat.sub(lambda m: body, text, count=1)
    sep = "" if not text or text.endswith("\n") else "\n"
    return text + sep + ("\n" if text.strip() else "") + body


def block_remove(text, markers):
    start, end = markers
    pat = re.compile(r"\n?" + re.escape(start) + r".*?" + re.escape(end) + r"\n?", re.S)
    return pat.sub("\n", text or "").strip("\n") + ("\n" if (text or "").strip() else "")


def three_way(current, base, new):
    if not shutil.which("git"):
        return None, False
    with tempfile.TemporaryDirectory() as td:
        paths = []
        for name, txt in (("cur", current), ("base", base), ("new", new)):
            p = Path(td) / name
            p.write_text(txt, encoding="utf-8")
            paths.append(str(p))
        r = subprocess.run(["git", "merge-file", "-p", "-L", "yours", "-L", "base", "-L", "keel", *paths],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=td)
        if not 0 <= r.returncode <= 127:  # that many conflicts; above it, git itself failed
            return None, False
        return r.stdout, r.returncode == 0


def _rename_content(content, old, new):
    return re.sub(rf"^name:\s*{re.escape(old)}\s*$", f"name: {new}", content, count=1, flags=re.M)


def _rename_dest(dest):
    p = Path(dest)
    if p.name == "SKILL.md":
        skill = p.parent.name
        return str(p.parent.parent / f"pk-{skill}" / "SKILL.md"), skill, f"pk-{skill}"
    return str(p.parent / f"pk-{p.name}"), p.stem, f"pk-{p.stem}"


# ======================================================================= plan
def _diff(old, new, dest):
    return "".join(difflib.unified_diff((old or "").splitlines(True), (new or "").splitlines(True),
                                        fromfile=f"a/{dest}", tofile=f"b/{dest}"))


def plan(root, scan, out_dir=None):
    root = Path(root)
    outs, ctx = generate(root, scan)
    st = load_state(root)
    staging = Path(out_dir or tempfile.mkdtemp(prefix="keel-"))
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    changes = []
    tidy_pv = tidy.preview(root, scan, ctx, outs, st)
    integrated = {x["path"] for x in tidy_pv["replaced"]}
    dests = {o["dest"] for o in outs}
    moved = layout.moves(root, st, dests)  # {old: new}: read there, written here
    came_from, texts = {new: old for old, new in moved.items()}, {}
    for o in outs:
        dest = o["dest"]
        was = came_from.get(dest, dest)
        target = root / was
        cur_text = read_text(target) if target.is_file() else None
        pre_sha = sha256_file(target) if target.is_file() else None
        tracked = st["files"].get(was)
        ch = {k: o[k] for k in ("dest", "mode", "section", "phase", "keys", "exec") if k in o}
        ch.update({"pre_sha": pre_sha, "action": None, "options": [], "default_decision": None})
        if was != dest:
            ch["moved_from"] = was
        new_text = None
        mode = o["mode"]

        if mode == "claude_md":
            if tracked and tracked.get("mode") == "block_md":
                mode = "block_md"
            elif cur_text is None or tracked:
                mode = "file"
            else:
                mode = "block_md"
            ch["mode"] = mode

        if mode == "once":
            if cur_text is None:
                ch["action"], new_text = "create", o["content"]
            else:
                ch["action"] = "skip"
            ch["workdata"] = True
        elif mode in ("file", "copy"):
            gen = o["content"]
            ch["generated_sha"] = sha256_text(gen)
            if cur_text is None:
                ch["action"], new_text = "create", gen
            elif tracked:
                if ch["generated_sha"] == tracked.get("generated_sha"):
                    ch["action"] = "unchanged"  # nothing new from keel; user edits (if any) are kept
                elif pre_sha == tracked.get("sha256"):
                    user_kept = tracked.get("sha256") != tracked.get("generated_sha")
                    if ch["generated_sha"] == tracked.get("generated_sha") or cur_text == gen:
                        ch["action"] = "unchanged"
                    elif user_kept:
                        ch["action"] = "conflict"
                    else:
                        ch["action"], new_text = "update", gen
                elif cur_text == gen:
                    ch["action"] = "unchanged"
                else:
                    ch["action"] = "conflict"
                if ch["action"] == "conflict":
                    new_text = gen
                    base = read_text(setup_dir(root) / "base" / was)
                    ch["options"] = ["keep", "new"]
                    ch["default_decision"] = "keep"
                    if base is not None:
                        merged, clean = three_way(cur_text, base, gen)
                        if merged is not None:
                            write_text(staging / "merged" / dest, merged)
                            ch["merge_clean"] = clean
                            ch["options"].append("merge")
                            if clean and (was != dest or any(old in cur_text for old in moved)):
                                ch["default_decision"] = "merge"  # their edits and the new paths: the old text names old places
                                texts[dest] = merged
            elif cur_text == gen:
                ch["action"] = "adopt"
            elif o.get("rename_on_conflict"):
                ch["action"] = "name_conflict"
                ch["options"] = ["rename", "skip", "replace"]
                ch["default_decision"] = "rename"
                rdest, old, new = _rename_dest(dest)
                ch["rename_to"] = rdest
                write_text(staging / "renamed" / rdest, _rename_content(gen, old, new))
                new_text = gen
            else:
                ch["action"] = "foreign"
                if dest in integrated:  # its content was integrated into this very file: no question needed
                    ch["default_decision"], ch["integrated"] = "replace", True
                else:
                    ch["options"] = ["keep", "replace"]
                    ch["default_decision"] = "keep"
                new_text = gen
        elif mode == "block_md":
            body = o["content"]
            body = re.sub(r"^<!-- generated-by:.*?-->\n", "", body)
            new_text = block_apply(cur_text, body.rstrip("\n").split("\n"), MD_BLOCK)
            ch["action"] = "unchanged" if new_text == cur_text else "merge"
            ch["block"] = list(MD_BLOCK)
        elif mode == "block":
            new_text = block_apply(cur_text, o["block"], o["markers"])
            ch["action"] = "unchanged" if new_text == cur_text else ("create" if cur_text is None else "merge")
            ch["block"] = list(o["markers"])
        elif mode == "json_merge":
            ours = o["json"]
            ch["generated"] = ours
            if cur_text is None:
                new_text = json.dumps(ours, ensure_ascii=False, indent=2) + "\n"
                ch["action"] = "create"
                _, contrib, _ = json_merge({}, ours)
                ch["contributions"] = contrib
            else:
                try:
                    existing = json.loads(cur_text)
                except ValueError as e:
                    ch["action"] = "error"
                    ch["error"] = f"existing file is not valid JSON: {e}"
                    changes.append(ch)
                    continue
                prev = st["contributions"].get(dest, []) if isinstance(st["contributions"].get(dest), list) else []
                before = existing
                base = st["generated"].get(dest)  # up to 0.14.0 only the contributions were recorded
                existing, prev, base = (layout.modern_hooks(layout.relocate(x, moved, root)) for x in (existing, prev, base))
                left = json_left_out(json_from(prev) if base is None else base, existing, ours)
                if left:
                    ch["left_out"] = left
                    ours = json_unmerge(ours, left)
                    prev = [c for c in prev if not any(c["path"] == x["path"] and c["value"] == x["value"] for x in left)]
                # entries we added earlier but no longer want (template/answers changed) are withdrawn first
                _, wanted, _ = json_merge({}, ours)
                stale = [c for c in prev if c["op"] in ("append", "set") and not _still_wanted(c, wanted)]
                base_json = json_unmerge(existing, stale) if stale else existing
                prev = [c for c in prev if c not in stale]
                merged, contrib, conflicts = json_merge(base_json, ours)
                ch["contributions"] = prev + [c for c in contrib if c not in prev]
                if stale:
                    ch["withdrawn"] = stale
                new_text = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
                ch["action"] = "unchanged" if merged == before else "merge"
                conflicts = [c for c in conflicts if not _ours_previously(prev, c)]
                if conflicts:
                    ch["scalar_conflicts"] = conflicts
                    ch["action"] = "conflict_json"
                    ch["options"] = ["keep", "new"]
                    ch["default_decision"] = "keep"
                    over = copy.deepcopy(merged)
                    for c in conflicts:
                        _set_path(over, c["path"], c["ours"])
                    write_text(staging / "override" / dest, json.dumps(over, ensure_ascii=False, indent=2) + "\n")
        if new_text is not None:
            write_text(staging / "files" / dest, new_text)
            d = _diff(cur_text, new_text, dest)
            if d:
                write_text(staging / "diffs" / (dest + ".diff"), d)
                ch["diff"] = str(staging / "diffs" / (dest + ".diff"))
            ch["new_sha"] = sha256_text(new_text)
            if ch["action"] not in ("conflict", "foreign", "name_conflict"):
                texts[dest] = new_text
            if mode in ("file", "copy"):
                write_text(staging / "base" / dest, o["content"])
        changes.append(ch)

    post = post_actions(root, scan, ctx, tidy_pv)
    summary = {}
    for c in changes:
        summary[c["action"]] = summary.get(c["action"], 0) + 1
    gone = layout.retired(root, st, dests, moved, "".join(texts.get(d) or read_text(root / d) or "" for d in (".claude/settings.json", ".mcp.json")))
    leaving = set(moved) | set(gone["remove"])
    refs = tidy.stale_references(root, leaving, tidy.emptied_dirs(root, leaving, dests), set(), texts)
    refs = [dict(r, now=moved.get(r["path"]) or ("removed" if r["path"] in leaving else layout.new_place(r["path"] + "/").rstrip("/"))) for r in refs]
    for kind, files in (("move", moved), ("remove", gone["remove"])):
        if files:
            summary[kind] = len(files)
    hooks = layout.git_hooks(st, [git_path(root / r["path"], f"hooks/{h}") for r in ctx["repos"] for h in layout.GIT_HOOKS])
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
        "moves": {"files": moved, "setup": setup_dir(root) != root / SETUP_DIR, "references": refs, "git_hooks": hooks},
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


def _still_wanted(contrib, wanted):
    """Is a previous contribution still part of what we generate now?"""
    for w in wanted:
        if w["op"] == "set":
            # a 'set' of a parent dict covers every nested value below it
            if contrib["path"][:len(w["path"])] == w["path"]:
                cur = w["value"]
                ok = True
                for k in contrib["path"][len(w["path"]):]:
                    if isinstance(cur, dict) and k in cur:
                        cur = cur[k]
                    else:
                        ok = False
                        break
                if ok and (cur == contrib["value"] or (isinstance(cur, list) and contrib["value"] in cur)):
                    return True
        elif w["path"] == contrib["path"] and w["value"] == contrib["value"]:
            return True
    return False


def _ours_previously(prev, conflict):
    return any(p.get("path") == conflict["path"] for p in prev if p.get("op") in ("set", "override"))


def _set_path(d, path, value):
    cur = d
    for k in path[:-1]:
        cur = cur.setdefault(k, {})
    cur[path[-1]] = value


def tree_preview(changes):
    lines = []
    for c in sorted(changes, key=lambda c: c["dest"]):
        lines.append(f'{c["action"]:<14} {c["dest"]}')
    return "\n".join(lines)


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


# ======================================================================= apply
def apply(root, staging, decisions):
    root = Path(root)
    staging = Path(staging)
    plan_data = read_json(staging / "changes.json")
    if not plan_data:
        raise SystemExit("no changes.json in staging; run plan first")
    stale = [c["dest"] for c in plan_data["changes"]
             if c["action"] not in ("error",) and sha256_file(root / c.get("moved_from", c["dest"])) != c["pre_sha"]]
    going = (plan_data.get("retired") or {}).get("remove") or {}
    stale += [rel for rel, sha in going.items() if sha256_file(root / rel) != sha]
    if stale:
        return {"ok": False, "error": "files changed since plan; run plan again", "stale": stale}
    for c in plan_data["changes"]:  # before anything is written
        if c["action"] == "conflict" and (decisions.get(c["dest"]) or c["default_decision"]) == "merge" \
                and "<<<<<<< " in (read_text(staging / "merged" / c["dest"]) or ""):
            return {"ok": False, "error": f"unresolved conflict markers in {staging / 'merged' / c['dest']}; edit it or choose keep/new"}
    mv = plan_data.get("moves") or {}
    moved = mv.get("files") or {}
    st = load_state(root)
    ts = new_backup(root)
    bdir = root / BACKUP_DIR / ts
    created, modified, skipped, renamed = [], [], [], []

    def backup(dest):
        src = root / dest
        if src.is_file():
            dst = bdir / "files" / dest
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    for sf in ("answers.json", "state.json"):
        p = setup_dir(root) / sf
        if p.is_file():
            backup(rel_path(p, root))
    if moved or setup_dir(root) != root / SETUP_DIR:
        created += layout.copy_to_new_places(root, st, moved, backup)
        st["layout_moved"] = ts
    here = set(created)

    for c in plan_data["changes"]:
        dest, action = c["dest"], c["action"]
        decision = decisions.get(dest) or c.get("default_decision")
        staged = staging / "files" / dest
        target = root / dest
        write_from = None
        final_dest = dest
        if action in ("unchanged", "skip", "error"):
            if action == "unchanged" and c.get("generated") is not None:
                st["generated"][dest] = c["generated"]
            if action == "unchanged" and c["mode"] in ("file", "copy"):
                tracked = st["files"].get(dest, {})
                if not tracked:
                    st["files"][dest] = _file_record(c, root / dest, tracked)
            continue
        if action == "adopt":
            st["files"][dest] = _file_record(c, target, {})
            _save_base(root, staging, dest)
            continue
        if action in ("create", "update", "merge"):
            write_from = staged
        elif action == "conflict":
            if decision == "new":
                write_from = staged
            elif decision == "merge":
                merged = staging / "merged" / dest
                write_from = merged
            else:  # keep: remember that the user's version is intentional
                rec = st["files"].get(dest, {})
                rec.update({"sha256": sha256_file(target), "generated_sha": c["generated_sha"],
                            "template_version": plugin_version(), "kept": True})
                st["files"][dest] = rec
                _save_base(root, staging, dest)
                skipped.append(dest)
                continue
        elif action == "name_conflict":
            if decision == "skip":
                skipped.append(dest)
                continue
            if decision == "rename":
                final_dest = c["rename_to"]
                write_from = staging / "renamed" / final_dest
                renamed.append({"from": dest, "to": final_dest})
            else:
                write_from = staged
        elif action == "foreign":
            if decision != "replace":
                skipped.append(dest)
                continue
            write_from = staged
        elif action == "conflict_json":
            write_from = (staging / "override" / dest) if decision == "new" else staged
            if decision == "new":
                prev = st["contributions"].get(dest, [])
                for sc in c.get("scalar_conflicts", []):
                    c.setdefault("contributions", prev).append(
                        {"op": "override", "path": sc["path"], "value": sc["ours"], "previous": sc["existing"]})
        target = root / final_dest
        existed = target.exists()
        if final_dest in here:  # moved a moment ago: its old version is in the backup under its old name
            pass
        elif existed:
            backup(final_dest)
            modified.append(final_dest)
        else:
            created.append(final_dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(write_from, target)
        if c.get("exec"):
            os.chmod(target, 0o755)
        if c["mode"] in ("file", "copy"):
            rec = _file_record(c, target, st["files"].get(final_dest, {}))
            if final_dest != dest:
                rec["generated_sha"] = sha256_file(target)
                rec["renamed_from"] = dest
            st["files"][final_dest] = rec
            if final_dest == dest:
                _save_base(root, staging, dest)
        elif c["mode"] in ("json_merge", "block", "block_md"):
            st["files"][dest] = {"mode": c["mode"], "sha256": sha256_file(target), "section": c["section"],
                                 "phase": c["phase"], "keys": c.get("keys", []), "created": not existed or
                                 st["files"].get(dest, {}).get("created", False), "template_version": plugin_version()}
            if c.get("generated") is not None:
                st["generated"][dest] = c["generated"]
            if c.get("contributions") is not None:
                st["contributions"][dest] = c["contributions"]
            if c.get("block"):
                st["contributions"][dest] = {"block": c["block"]}
        elif c["mode"] == "once":
            st["files"][dest] = {"mode": "once", "workdata": True, "section": c["section"], "phase": c["phase"],
                                 "keys": c.get("keys", []), "created": True}
    for rel in going:
        backup(rel)
        (root / rel).unlink()
        st["files"].pop(rel, None)
        (setup_dir(root) / "base" / rel).unlink(missing_ok=True)
    dirs = {(root / rel).parent for rel in going}.union(*(layout.drop_pycache(root / rel) for rel in going))
    dirs |= layout.remove_old_places(root, moved)  # last: settings.json names the new places by now
    dirs |= layout.drop_forwarders(root)
    tidy.prune(root, {d for d in dirs if d.is_dir()}, st)
    git_hooks = layout.refresh_git_hooks((mv.get("git_hooks") or {}).get("refresh") or {})
    lost = [r for r in mv.get("references") or [] if r["now"] == "removed"]
    if lost:  # `validate` repeats them until fixed (it finds old names of moved files by itself)
        st["stale_references"] = (st.get("stale_references") or []) + lost[:50]
    write_json(bdir / "manifest.json", {"kind": "apply", "ts": ts, "created": created, "modified": modified, "removed": sorted(going)})
    st["template_version"] = plugin_version()
    st["keel_version"] = plugin_version()
    st["backups"].append({"ts": ts, "kind": "apply", "at": iso()})
    st["last_apply"] = iso()
    st["tidy"] = plan_data.get("tidy") or {}  # what `tidy` may touch: exactly what was reviewed
    save_state(root, st)
    return {"ok": True, "backup": rel_path(bdir, root), "created": created, "modified": modified,
            "skipped": skipped, "renamed": renamed, "removed": sorted(going), "moved": moved, "forwarders": [Path(f).name for f in layout.forwarders(moved)],
            "git_hooks_updated": git_hooks, "stale_references": mv.get("references") or [], "post_actions": plan_data.get("post_actions", [])}


def _file_record(c, target, prev):
    rec = dict(prev)
    rec.update({"mode": c["mode"], "sha256": sha256_file(target), "generated_sha": c.get("generated_sha"),
                "section": c["section"], "phase": c["phase"], "keys": c.get("keys", []),
                "template_version": plugin_version()})
    rec.pop("kept", None)
    return rec


def _save_base(root, staging, dest):
    src = Path(staging) / "base" / dest
    if src.is_file():
        dst = setup_dir(root) / "base" / dest
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


# ======================================================================= reset / restore
def _is_workdata(dest):
    return any(dest == w or dest.startswith(w + "/") for w in WORKDATA)


def reset_plan(root, include_workdata=False):
    root = Path(root)
    st = load_state(root)
    delete, unmerge, keep = [], [], []
    for dest, rec in st["files"].items():
        p = root / dest
        if not p.exists():
            continue
        if rec.get("workdata") or _is_workdata(dest):
            (delete if include_workdata else keep).append(dest)
            continue
        if rec.get("mode") in ("json_merge", "block", "block_md"):
            unmerge.append({"dest": dest, "mode": rec["mode"], "created": rec.get("created", False)})
        else:
            state_note = "modified" if sha256_file(p) != rec.get("sha256") else "ok"
            delete.append(dest if state_note == "ok" else dest + "  [modified by user]")
    # stray files carrying our header but not in state
    cdir = root / ".claude"
    if cdir.is_dir():
        for p in cdir.rglob("*"):
            rel = rel_path(p, root)
            if not p.is_file() or rel.startswith((BACKUP_DIR, SETUP_DIR + "/", OLD_SETUP_DIR + "/")) or rel in st["files"]:
                continue
            if _is_workdata(rel):
                continue
            head = (read_text(p) or "")[:400]
            if HEADER_RE.search(head):
                delete.append(rel)
    if include_workdata:
        for w in WORKDATA:
            p = root / w
            if p.is_dir():
                delete += [rel_path(x, root) for x in p.rglob("*") if x.is_file()]
            elif p.is_file():
                delete.append(w)
    else:
        for w in WORKDATA:
            if (root / w).exists() and w not in keep:
                keep.append(w)
    delete = sorted(set(delete))
    setup_files = [rel_path(x, root) for x in setup_dir(root).rglob("*") if x.is_file()] if setup_dir(root).is_dir() else []
    return {"delete": delete, "unmerge": unmerge, "keep": sorted(set(keep)), "setup_state": setup_files,
            "git_config": st.get("git_config", []), "include_workdata": include_workdata}


def reset(root, include_workdata=False, dry_run=True):
    root = Path(root)
    rp = reset_plan(root, include_workdata)
    if dry_run:
        rp["dry_run"] = True
        return rp
    st = load_state(root)
    ts = new_backup(root)
    bdir = root / BACKUP_DIR / ts
    files = [d.split("  [")[0] for d in rp["delete"]] + [u["dest"] for u in rp["unmerge"]] + rp["setup_state"]
    for dest in files:
        src = root / dest
        if src.is_file():
            dst = bdir / "files" / dest
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for dest in [d.split("  [")[0] for d in rp["delete"]]:
        try:
            (root / dest).unlink()
        except FileNotFoundError:
            pass
        parent = (root / dest).parent
        while parent != root and not str(parent).startswith(str(root / ".claude")) and parent.is_dir() \
                and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    for u in rp["unmerge"]:
        p = root / u["dest"]
        contrib = st["contributions"].get(u["dest"])
        if u["mode"] == "json_merge":
            try:
                data = json.loads(read_text(p) or "{}")
            except ValueError:
                continue
            data = json_unmerge(data, contrib or [])
            if u["created"] and (not data or set(data) <= {"$schema"}):
                p.unlink()
            else:
                write_text(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        else:
            markers = (contrib or {}).get("block") or (MD_BLOCK if u["mode"] == "block_md" else IGN_BLOCK)
            text = block_remove(read_text(p), markers)
            if u["created"] and not text.strip():
                p.unlink()
            else:
                write_text(p, text)
    if setup_dir(root).is_dir():
        shutil.rmtree(setup_dir(root))
    _prune_empty(root / ".claude", root / BACKUP_DIR)
    write_json(bdir / "manifest.json", {"kind": "reset", "ts": ts, "deleted": rp["delete"],
                                        "unmerged": [u["dest"] for u in rp["unmerge"]],
                                        "include_workdata": include_workdata})
    rp.update({"dry_run": False, "backup": rel_path(bdir, root),
               "restore_hint": f"/keel:setup-reset --restore {ts}"})
    return rp


def _prune_empty(d, backup_dir):
    """Remove empty directories under d (never the backup tree)."""
    if not d.is_dir():
        return
    for p in sorted(d.rglob("*"), key=lambda x: -len(x.parts)):
        if not p.is_dir() or p == backup_dir or backup_dir in p.parents:
            continue
        if not any(p.iterdir()):
            p.rmdir()


def list_backups(root):
    b = Path(root) / BACKUP_DIR
    if not b.is_dir():
        return []
    out = []
    for d in sorted(b.iterdir()):
        if d.name == "history":  # earlier versions of entries changed by memory_update
            continue
        m = read_json(d / "manifest.json", {}) or {}
        out.append({"ts": d.name, "kind": m.get("kind"), "files": sum(1 for x in (d / "files").rglob("*") if x.is_file()) if (d / "files").is_dir() else 0})
    return out


def restore(root, ts, dry_run=True):
    root = Path(root)
    bdir = root / BACKUP_DIR / ts
    m = read_json(bdir / "manifest.json")
    if not m:
        raise SystemExit(f"backup {ts} not found; available: {[b['ts'] for b in list_backups(root)]}")
    files = [rel_path(p, bdir / "files") for p in (bdir / "files").rglob("*") if p.is_file()] if (bdir / "files").is_dir() else []
    to_delete = m.get("created", []) if m.get("kind") in ("apply", "tidy", "skills") else []
    new_setup = root / SETUP_DIR
    if f"{OLD_SETUP_DIR}/state.json" in files and new_setup.is_dir():
        at = load_state(root).get("layout_moved")
        if at and ts[:1].isdigit() and ts < at and m.get("kind") != "reset":
            raise SystemExit(f"backup {ts} is from before keel moved its files to .claude/keel/ and holds only a part of them; "
                             f"restore {at} first, then this one")
        to_delete = sorted(set(to_delete) | {rel_path(p, root) for p in new_setup.rglob("*") if p.is_file()})
    res = {"ts": ts, "kind": m.get("kind"), "restore": sorted(files), "delete_created": to_delete, "dry_run": dry_run}
    if dry_run:
        return res
    pre = root / BACKUP_DIR / (ts_compact() + "_pre-restore")
    for rel in files + to_delete:
        src = root / rel
        if src.is_file():
            dst = pre / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    write_json(pre / "manifest.json", {"kind": "pre-restore", "ts": pre.name, "of": ts})
    for rel in files:
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bdir / "files" / rel, dst)
    for rel in to_delete:
        if rel not in files and (root / rel).is_file():
            (root / rel).unlink()
    _prune_empty(root / ".claude/keel", root / BACKUP_DIR)
    if (root / ".claude/keel").is_dir() and not any((root / ".claude/keel").iterdir()):
        (root / ".claude/keel").rmdir()
    res["pre_restore_backup"] = rel_path(pre, root)
    return res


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


def status(root, scan):
    from .questions import load_bank
    root = Path(root)
    st = load_state(root)
    bank = load_bank()
    phases = [{"id": p["id"], "status": st["phases"].get(p["id"], {}).get("status", "pending")} for p in bank["phases"]]
    files = []
    for dest, rec in sorted(st["files"].items()):
        p = root / dest
        if not p.exists():
            s = "missing"
        elif rec.get("workdata") or rec.get("mode") == "once":
            s = "workdata"
        elif rec.get("kept"):
            s = "kept-user-version"
        elif sha256_file(p) == rec.get("sha256"):
            s = "ok"
        else:
            s = "modified"
        files.append({"dest": dest, "status": s, "phase": rec.get("phase"), "keys": rec.get("keys", []),
                      "mode": rec.get("mode")})
    tv = st.get("template_version")
    return {
        "initialized": state_exists(root),
        "keel_version": plugin_version(),
        "template_version": tv,
        "upgrade_available": bool(tv) and tv != plugin_version(),
        "phases": phases,
        "files": files,
        "last_apply": st.get("last_apply"),
        "backups": list_backups(root)[-5:],
        "folder_trusted": folder_trusted(root),
        "validate": validate(root, scan) if state_exists(root) else None,
    }


def _env_in_git(root, scan):
    """Env files that git has already, or would take with the next `git add .`. Names only."""
    out = []
    for f in scan.get("env_files", []):
        p = root / f
        if re.search(r"example|sample|template|\.dist$", p.name) or not p.is_file():
            continue

        def git(*args):
            try:
                return subprocess.run(["git", "-C", str(p.parent), *args, "--", p.name], capture_output=True, timeout=10).returncode
            except (OSError, subprocess.SubprocessError):
                return -1
        if git("ls-files", "--error-unmatch") == 0:
            out.append(f"{f}: git tracks this env file, so its values are in the repository; if they are real, run `git rm --cached` on it, "
                       "add it to .gitignore and replace the secrets, since the history keeps them")
        elif git("check-ignore", "-q") == 1:
            out.append(f"{f}: not in .gitignore, so `git add .` would take it")
    return out[:20]


def validate(root, scan):
    root = Path(root)
    problems, warnings = [], []
    setup_rel = rel_path(setup_dir(root), root)
    for rel in (".claude/settings.json", ".mcp.json", layout.place(root, ".claude/keel/hooks/keel-hooks.json"), ".claude/settings.local.json",
                f"{setup_rel}/answers.json", f"{setup_rel}/state.json"):
        p = root / rel
        if p.is_file():
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError as e:
                problems.append(f"{rel}: invalid JSON ({e})")
    settings = read_json_safe(root / ".claude/settings.json") or {}
    for k in settings:
        if k not in KNOWN_SETTINGS:
            warnings.append(f".claude/settings.json: unknown top-level key '{k}' (check Claude Code docs)")
    for ev, entries in (settings.get("hooks") or {}).items():
        for e in entries:
            for h in e.get("hooks", []):
                m = re.search(r'\$CLAUDE_PROJECT_DIR/([^"\s]+)', h.get("command", ""))
                if m:
                    hp = root / m.group(1)
                    if not hp.is_file():
                        problems.append(f"hook {ev}: script missing {m.group(1)}")
                    elif not os.access(hp, os.X_OK):
                        warnings.append(f"hook {ev}: {m.group(1)} not executable")
    for md in [root / "CLAUDE.md"] + [root / r["path"] / "CLAUDE.md" for r in scan.get("repos", []) if r["path"] != "."]:
        if not md.is_file():
            continue
        text = md.read_text(encoding="utf-8")
        n = text.count("\n")
        if n > 150:
            warnings.append(f"{rel_path(md, root)}: {n} lines (> 150)")
        for imp in re.findall(r"(?:^|\s)@([\w./-]+\.md)\b", text):
            if not (md.parent / imp).is_file():
                problems.append(f"{rel_path(md, root)}: @{imp} does not exist")
    if (root / layout.place(root, ".claude/keel/hooks/env_guard.py")).is_file():
        for c in envdocs.conflicts(root, scan)[:10]:
            warnings.append(f"{c['file']}:{c['line']}: tells Claude to read {c['env']}, which the env guard blocks; let a script load it instead")
    st = load_state(root)
    for dest, rec in st["files"].items():
        if rec.get("kept") and dest.startswith(layout.OWN) and layout.still_old(read_text(root / dest) or ""):
            warnings.append(f"{dest}: your version still looks in the old folders (.claude/hooks, ...), where nothing is left; use the new version or a merge")
    warnings += _env_in_git(root, scan)
    old_hooks = layout.git_hooks(st, [git_path(root / r["path"], f"hooks/{h}") for r in scan.get("repos", []) for h in layout.GIT_HOOKS])
    if setup_dir(root) == root / SETUP_DIR:
        for h in [*old_hooks["refresh"], *old_hooks["changed"]]:
            problems.append(f"{rel_path(h, root)}: looks for the secret scanner in the old folder and lets commits through; "
                            f"copy {layout.GIT_HOOK} over it")
    for r in tidy.stale_references(root, layout.old_names(root), set(), set())[:10]:
        warnings.append(f"{r['file']}:{r['line']}: names {r['path']}, which is now {layout.new_place(r['path'])}")
    refs = tidy.unfixed_references(root, load_state(root))
    for r in refs[:10]:
        warnings.append(f"{r['file']}:{r['line']}: still points to {r['path']}, which the clean-up removed")
    if len(refs) > 10:
        warnings.append(f"… and {len(refs) - 10} more references to files the clean-up removed")
    if (root / layout.place(root, ".claude/keel/codemap/codemap.py")).is_file() and not _codemap().find_graphify():
        warnings.append("code map: graphify is not installed on this machine, so lookups use text search only "
                        f"(uv tool install graphifyy=={_codemap().TESTED_GRAPHIFY})")
    agents_dir = root / ".claude/agents"
    if agents_dir.is_dir():
        for a in agents_dir.glob("*.md"):
            fm = re.match(r"^---\n(.*?)\n---\n", a.read_text(encoding="utf-8"), re.S)
            if not fm:
                problems.append(f"{rel_path(a, root)}: missing frontmatter")
                continue
            body = fm.group(1)
            for f in ("name", "description"):
                if not re.search(rf"^{f}:\s*\S", body, re.M):
                    problems.append(f"{rel_path(a, root)}: missing {f}")
            m = re.search(r"^model:\s*(\S+)", body, re.M)
            if m and m.group(1) not in AGENT_MODELS and not m.group(1).startswith("claude-"):
                warnings.append(f"{rel_path(a, root)}: unusual model '{m.group(1)}'")
    if scan.get("root_is_git") and shutil.which("git"):
        for probe in (".claude/settings.local.json", ".claude/.backup/x"):
            r = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", probe], capture_output=True)
            if r.returncode != 0:
                problems.append(f"{probe} is not git-ignored")
    for p in list((root / ".claude").rglob("*")) if (root / ".claude").is_dir() else []:
        rel = rel_path(p, root)
        if not p.is_file() or rel.startswith((BACKUP_DIR, ".claude/.cache")) or rel.endswith("settings.local.json"):
            continue
        text = read_text(p) or ""
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                problems.append(f"{rel}: looks like it contains a secret ({pat.pattern[:20]}…)")
                break
    return {"ok": not problems, "problems": problems, "warnings": warnings}


def read_json_safe(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
