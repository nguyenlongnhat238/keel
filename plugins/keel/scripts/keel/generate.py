"""What setup writes: every file of the manifest, and the generated settings, MCP and ignore files."""
import copy
import json
import os
import re
import subprocess
from pathlib import Path

from . import experts, facts, layout, legacy
from .context import build_context, stack_permissions
from .engine import render
from .state import load_answers, load_state
from .util import TEMPLATES, eval_when, plugin_version, read_json, read_text, rel_path

IGN_BLOCK = ("# >>> keel (managed, do not edit inside)", "# <<< keel")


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
