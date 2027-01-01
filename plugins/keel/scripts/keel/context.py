"""Build the template rendering context from scan + answers."""
import re
from pathlib import Path

from .experts import TEAM
from .scan import fill, load_stacks
from .tidy import SOURCE_DIR, move_target, parse_map
from .util import now, plugin_version, unflatten

ROLE_LABELS = {
    "vi": {"backend": "Backend API", "web": "Web frontend", "mobile": "Mobile app", "shared": "Shared lib / Infra"},
    "en": {"backend": "Backend API", "web": "Web frontend", "mobile": "Mobile app", "shared": "Shared lib / Infra"},
}
LANG_NAMES = {"vi": {"vi": "Tiếng Việt", "en": "tiếng Anh"}, "en": {"vi": "Vietnamese", "en": "English"}}
DEFAULT_MODELS = {"planner": "opus", "coder": "sonnet", "explorer": "haiku", "reviewer": "sonnet", "doc-writer": "haiku",
                  "engineer": "sonnet", **{t[0]: "sonnet" for t in TEAM}}
DEFAULT_EFFORTS = {**{k: "medium" for k in DEFAULT_MODELS}, "explorer": "low", "doc-writer": "low", "planner": "high"}
VALID_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
VALID_MODELS = {"opus", "sonnet", "haiku", "fable", "inherit"}
STRATEGIES = {
    "master_testing": {"main": "master", "base": "testing", "merge": "squash"},
    "gitflow": {"main": "main", "base": "develop", "merge": "merge --no-ff"},
    "trunk": {"main": "main", "base": "main", "merge": "squash"},
    "github_flow": {"main": "main", "base": "main", "merge": "squash"},
}
SKILL_PACKS = {"superpowers", "frontend-design", "mattpocock-skills", "motion"}
PLUGIN_IDS = {
    # superpowers, frontend-design, motion and mattpocock-skills are skill packs: _vendor_ctx copies them into .claude/skills/
    "review_security": ["code-review", "security-guidance"],
}


BRANCH_TOKEN = r"[A-Za-z][\w./-]*"


def parse_strategy(text, detected=None):
    """Turn a custom strategy ('master + staging (merge: squash)', 'master + staging như source hiện tại',
    'develop only') into {main, base, merge}. Falls back to what the scan detected, then to main."""
    t = str(text or "")
    st = {}
    m = re.search(rf"\b({BRANCH_TOKEN})\s*(?:\+|->|→|&|,|and|và)\s*({BRANCH_TOKEN})", t)
    if m:
        st = {"main": m.group(1), "base": m.group(2)}
    else:
        m = re.search(rf"\b({BRANCH_TOKEN})\s+only\b", t)
        if m:
            st = {"main": m.group(1), "base": m.group(1)}
    det = (detected or {}).get("strategy") or {}
    if det:  # "như source code hiện tại" / "as in the repo", or the same branches as detected
        d = parse_strategy(det.get("value"))
        if not st:
            st = d
        elif (st["main"], st["base"]) == (d["main"], d["base"]):
            st["merge"] = d["merge"]
    if re.search(r"merge:\s*merge|merge commit|--no-ff", t, re.I):
        st["merge"] = "merge --no-ff"
    elif re.search(r"rebase", t, re.I):
        st["merge"] = "rebase"
    return {"main": st.get("main", "main"), "base": st.get("base", st.get("main", "main")),
            "merge": st.get("merge", "squash")}


def repo_strategy(text, repo, default):
    """{main, base, merge, own} of one repo: its own strategy (`repos.<id>.strategy`) or the project's."""
    t = str(text or "").strip()
    if not t:
        return dict(default, own=False)
    known = {"trunk-based": "trunk", "github flow": "github_flow", "master + testing": "master_testing"}
    st = STRATEGIES.get(known.get(t.lower(), t.lower()))
    if st and st["main"] == st["base"]:  # one long-lived branch: whichever this repo really has
        have = [*(repo.get("branches") or []), *(repo.get("remote_branches") or {})]
        main = next((b for b in ("main", "master") if b in have), st["main"])
        st = dict(st, main=main, base=main)
    elif not st:
        st = parse_strategy(f"{t} only" if re.fullmatch(BRANCH_TOKEN, t) else t)
    return dict(st, own=True)


def parse_kv(text, seps=r"[;,\n]"):
    out = {}
    for part in re.split(seps, text or ""):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def _lsp_plugins(scan, vals, stacks):
    out = set()
    for r in scan.get("repos", []):
        if r.get("stack") and stacks.get(r["stack"], {}).get("lsp_plugin"):
            out.add(stacks[r["stack"]]["lsp_plugin"])
    for k, v in vals.items():
        if k.startswith("scaffold.") and k.endswith(".stack") and stacks.get(v, {}).get("lsp_plugin"):
            out.add(stacks[v]["lsp_plugin"])
    return sorted(out)


def skill_imports(vals):
    return [n for n in re.split(r"[,\s]+", str(vals.get("skills.import") or "")) if re.match(r"^[\w.-]+(@[\w.-]+)?$", n)]


def plugin_list(scan, vals, stacks):
    sel = vals.get("plugins.selected") or []
    if isinstance(sel, str):
        sel = [sel]
    ids = []
    for s in sel:
        if s == "lsp":
            ids += _lsp_plugins(scan, vals, stacks)
        else:
            ids += PLUGIN_IDS.get(s, [])
    other = vals.get("plugins.other") or ""
    if other.strip().lower() in ("none", "không", "khong"):
        return []
    for name in re.split(r"[,\s]+", other):
        if name and re.match(r"^[\w.@/-]+$", name):
            ids.append(name)
    out, copied = [], set(skill_imports(vals))
    for i in ids:
        if i in copied or i.split("@")[0] in SKILL_PACKS:
            continue  # its skills live in .claude/skills/, nothing to install
        full = i if "@" in i else f"{i}@claude-plugins-official"
        if full not in out:
            out.append(full)
    return out


PKG_RE = re.compile(r"^(@[\w.-]+/)?[A-Za-z0-9][\w.-]*(\[[\w,.-]+\])?([<>=!~^@][\w.,<>=!~^*-]*)?$")


def _clean(v):
    return re.sub(r"\s*\(Recommended\)\s*$", "", v) if isinstance(v, str) else v


def _pick(entries, answer):
    """Find a stack entry (str or {id,label}) by answered id/label; fall back to the first (the recommended one)."""
    for e in entries or []:
        eid = e.get("id") if isinstance(e, dict) else _clean(e)
        label = e.get("label") if isinstance(e, dict) else eid
        if answer is not None and str(answer).strip().lower() in (str(eid).lower(), str(label).lower()):
            return e
    return (entries or [None])[0] if answer is None else None


def scaffold_part(stacks, vals, role, lang):
    """One planned source part with every choice resolved (answers first, else the stack's recommended value)."""
    g = lambda k: vals.get(f"scaffold.{role}.{k}")  # noqa: E731
    sid = g("stack")
    st = stacks.get(sid, {})
    sc = st.get("scaffold", {})
    pms = [p["id"] for p in st.get("package_managers", [])]
    pm = g("pm") if g("pm") in pms else (pms[0] if pms else g("pm"))
    rt_ans = g("runtime")
    rt = _pick(sc.get("runtimes"), rt_ans)
    runtime = rt["id"] if isinstance(rt, dict) else (rt_ans if rt_ans and re.match(r"^\d+(\.\d+)*$", str(rt_ans)) else None)
    ver = _pick(sc.get("versions"), g("version")) or _pick(sc.get("versions"), None)
    lib_ids = g("libs")
    if lib_ids is None:
        lib_ids = [x["id"] for x in sc.get("libraries", []) if x.get("default")]
    libs = [x for x in sc.get("libraries", []) if x["id"] in (lib_ids or [])]
    extra_raw = vals.get(f"scaffold.{role}.libs_extra") or ""
    extra = [x.strip() for x in re.split(r"[,;\n]+", extra_raw) if x.strip()]  # one package per comma: spaces stay inside

    def field(key, lst):
        ans = g(key)
        if ans is not None:
            return _clean(ans)
        return _clean(lst[0]) if lst else None
    return {
        "role": role,
        "role_label": ROLE_LABELS[lang].get(role, role),
        "name": g("name") or role,
        "stack": sid,
        "stack_name": st.get("name", sid),
        "language": st.get("language"),
        "pm": pm,
        "runtime": runtime,
        "version": ver.get("id") if isinstance(ver, dict) else None,
        "version_label": ver.get("label") if isinstance(ver, dict) else None,
        "structure": field("structure", sc.get("structures")),
        "test": field("test", sc.get("test_frameworks")),
        "linter": field("linter", sc.get("linters")),
        "orm": field("orm", sc.get("orm")),
        "db": g("db") or ("postgresql" if role == "backend" else None),
        "api": field("api", sc.get("api_styles")),
        "auth": g("auth") if role == "backend" else None,
        "libs": [x["id"] for x in libs],
        "libs_label": ", ".join(x.get("label", x["id"]) for x in libs),
        "libs_extra": [x for x in extra if PKG_RE.match(x)],
        "libs_rejected": [x for x in extra if not PKG_RE.match(x)],
        "docker": vals.get("scaffold.docker", "compose"),
    }


def _vendor_ctx(vals):
    """Skill packs copied into .claude/skills/. Nothing is installed at user level: every project has its own set."""
    from .util import TEMPLATES, read_json

    def meta(name):
        return read_json(TEMPLATES / "vendor" / name / "VENDOR.json") or {"groups": {}}

    pocock = vals.get("vendor.mattpocock")
    pocock = [] if pocock is None else [pocock] if isinstance(pocock, str) else pocock
    sel = vals.get("plugins.selected") or []
    sel = ([sel] if isinstance(sel, str) else sel) + re.split(r"[,\s]+", vals.get("plugins.other") or "")
    if (vals.get("plugins.other") or "").strip().lower() in ("none", "không", "khong"):
        sel = []
    groups = meta("mattpocock-skills")["groups"]
    packs = [{"name": "mattpocock-skills", "skills": list(dict.fromkeys(s for g in pocock for s in groups.get(g, [])))}]
    if "superpowers" in sel:
        # one debugging and one TDD skill are enough: two with the same trigger compete for every bug report
        dup = {"systematic-debugging", "test-driven-development"} if "debug_tdd" in pocock else set()
        packs.append({"name": "superpowers", "skills": [s for s in meta("superpowers")["groups"].get("all", []) if s not in dup]})
    if "frontend-design" in sel:
        packs.append({"name": "frontend-design", "skills": ["frontend-design"]})
    if "motion" in sel or "motion" in (vals.get("vendor.motion") or []):
        packs.append({"name": "motion", "skills": ["animate"]})
    packs = [p for p in packs if p["skills"]]
    skills = [s for p in packs for s in p["skills"]]
    return {"packs": packs, "skills": skills, "any": bool(skills),
            "domain": bool({"domain-modeling", "improve-codebase-architecture"} & set(skills))}


def _docs_ctx(scan, vals, mode, cleanup, outside):
    items = []
    integrated = parse_map(vals.get("tidy.docs")) if mode == "synthesize" else {}
    for it in (scan.get("docs") or {}).get("items", []):
        path, top = it["path"], it["path"].split("/", 1)[0]
        if cleanup == "move" and top in outside and it["repo"] is None:
            from .docsrc import moved_path
            path = moved_path(it["path"], outside)
        if it["path"] in integrated:
            if not any(d.startswith(SOURCE_DIR) for d in integrated[it["path"]]):
                continue  # its content now lives in keel's own docs and the file goes away
            path = move_target(it["path"])
        items.append(dict(it, shown_path=path, gone=cleanup == "delete" and top in outside and it["repo"] is None,
                          where=it["repo"] or ("root" if not it["in_git"] else ".")))
    return {"mode": mode, "used": mode in ("synthesize", "index"), "synthesize": mode == "synthesize",
            "digest": vals.get("docs.digest"), "items": items, "cleanup": cleanup, "outside": outside,
            "cleanup_active": cleanup in ("move", "delete")}


def _legacy_ctx(scan, vals):
    mode = vals.get("legacy.mode", "none")
    inherit = mode in ("inherit", "other_path")
    carry = vals.get("legacy.carry")
    if carry is None:
        carry = ["custom", "rules", "workdata", "permissions"] if inherit else []
    if isinstance(carry, str):
        carry = [carry]
    return {"mode": mode, "inherit": inherit, "used": mode != "none",
            "carry": carry if inherit else [], "notes": vals.get("legacy.notes"),
            "sources": (scan.get("legacy") or {}).get("carry_sources", [])}


def _repos_ctx(scan, vals, lang):
    repos = []
    for r in scan.get("repos", []):
        rid = r["id"]
        role = vals.get(f"repos.{rid}.role") or r.get("role_hint") or "backend"
        if role not in ROLE_LABELS["en"]:
            role_label = str(role)
        else:
            role_label = ROLE_LABELS[lang][role]
        cmds = {} if vals.get(f"repos.{rid}.commands_mode") == "later" else dict(r.get("commands") or {})
        if vals.get(f"repos.{rid}.commands_mode", "custom") == "custom":  # not a leftover of an earlier answer
            cmds.update(parse_kv(vals.get(f"repos.{rid}.commands_custom")))
        cmds = {k: v for k, v in cmds.items() if v and v.lower() not in ("none", "không", "-")}  # `test=`: no such command
        conv = vals.get(f"repos.{rid}.conventions")
        path = r["path"]
        repos.append(dict(r, **{
            "role": role,
            "role_label": role_label,
            "commands": cmds,
            "commands_list": [{"k": k, "v": v} for k, v in cmds.items()],
            "main_cmd": next((cmds[k] for k in ("test", "lint", "build") if cmds.get(k)), None),
            "conventions": conv,
            "conventions_file": f".claude/rules/{rid}-conventions.md" if conv else None,
            "path_glob": "**" if path == "." else f"{path}/**",
            "is_root": path == ".",
            "stack_label": r.get("stack_name") or "—",
            "claude_md_path": "CLAUDE.md" if path == "." else f"{path}/CLAUDE.md",
            "rel_root": "." if path == "." else "/".join([".."] * (path.count("/") + 1)),
        }))
    return repos


def _git_ctx(scan, vals, repos):
    strategy = vals.get("git.strategy", "master_testing")
    st = STRATEGIES.get(strategy) or parse_strategy(strategy, scan.get("git_detected"))
    for r in repos:
        r["git"] = repo_strategy(vals.get(f"repos.{r['id']}.strategy"), r, st)
    own_flow = [{"path": r["path"], **r["git"], "has_base": r["git"]["base"] != r["git"]["main"]} for r in repos
                if (r["git"]["main"], r["git"]["base"], r["git"]["merge"]) != (st["main"], st["base"], st["merge"])]
    return {
        "strategy": strategy,
        "strategy_custom": None if strategy in STRATEGIES else strategy,
        "commit_custom": None if vals.get("git.commit_style", "conventional_ticket") in
        ("conventional_ticket", "conventional", "free") else vals.get("git.commit_style"),
        "main": st["main"],
        "base": st["base"],
        "merge": st["merge"],
        "has_base": st["base"] != st["main"],
        "own_flow": own_flow,  # repos whose branches differ from the project's
        "strategy_note": None if strategy in STRATEGIES or re.fullmatch(
            rf"{BRANCH_TOKEN}( \+ {BRANCH_TOKEN}| only) \(merge: [\w -]+\)", str(strategy)) else strategy,
        "branch_naming": vals.get("git.branch_naming", "feature/<ticket>-<slug>"),
        "commit_style": vals.get("git.commit_style", "conventional_ticket"),
        "autocommit": vals.get("git.autocommit") == "yes",
        "token": vals.get("git.token", "cli_auth"),
        "identity": vals.get("git.identity"),
        "remote_kinds": scan.get("remote_kinds", []),
        "has_gitlab": "gitlab" in scan.get("remote_kinds", []),
        "has_github": "github" in scan.get("remote_kinds", []),
    }


def _docs_dir(scan, vals, docs_cleanup, outside):
    docs_dir = vals.get("docs.dir") or ("claude-docs" if scan.get("root_is_git") else "docs")
    if (docs_cleanup in ("move", "delete") and docs_dir in outside) or (
            vals.get("docs.cleanup") in ("move", "delete") and not scan.get("docs_outside") and docs_dir == "docs"
            and not (Path(scan.get("root", ".")) / "docs").is_dir()):
        docs_dir = ".claude/docs"  # the root docs folder goes away; keel's own docs live with the setup
    if docs_dir not in ("docs", "claude-docs", ".claude/docs"):
        docs_dir = re.sub(r"[^\w./-]", "", str(docs_dir)).strip("/") or "docs"
    return docs_dir


def _tickets_ctx(vals):
    platforms = vals.get("tickets.platforms") or []
    if isinstance(platforms, str):
        platforms = [platforms]
    tickets_other = vals.get("tickets.other")
    return {
        "platforms": platforms,
        "other": tickets_other,
        "details": vals.get("tickets.details"),
        "any": bool(platforms or tickets_other),
        "mcp": vals.get("tickets.mcp") == "mcp_json",
        "connector": vals.get("tickets.mcp") == "have_connector",  # signed in at user level: readable, nothing to add
    }


def _agents_ctx(vals):
    models, efforts = dict(DEFAULT_MODELS), dict(DEFAULT_EFFORTS)
    if vals.get("agents.mode") == "custom":
        for k, v in parse_kv(vals.get("agents.models")).items():
            for part in re.split(r"[/\s]+", v.lower()):  # agent=model, agent=effort or agent=model/effort
                if k in models and part in VALID_MODELS:
                    models[k] = part
                elif k in efforts and part in VALID_EFFORTS:
                    efforts[k] = part
    return {"enabled": vals.get("agents.mode", "suggested") != "none", "models": models, "efforts": efforts}


def _workflow_ctx(vals):
    daily = vals.get("workflow.daily") or []
    hooks = vals.get("workflow.hooks") or []
    history = vals.get("workflow.memories", "yes") == "yes" or vals.get("workflow.plans", "yes") == "yes"
    store = vals.get("workflow.memory_store", "sqlite")
    return {
        "memories": vals.get("workflow.memories", "yes") == "yes",
        "plans": vals.get("workflow.plans", "yes") == "yes",
        "store": store,
        "memdb": store in ("sqlite", "db") and history,
        "db": store == "db" and history,
        "team": store == "db" and history and vals.get("workflow.team_db") == "postgres",
        "start_task": "start-task" in daily,
        "finish_task": "finish-task" in daily,
        "sync_context": "sync-context" in daily,
        "any_daily": bool(daily),
        "session_start": "session_start" in hooks,
        "stop_reminder": "stop_reminder" in hooks,
        "ticket_context": "ticket_context" in hooks,
        "update_notice": "update_notice" in hooks,
    }


def build_context(scan, answers):
    vals = answers.get("values", {})
    lang = answers.get("lang") or vals.get("lang.chat") or "vi"
    if lang not in ("vi", "en"):
        lang = "en"
    repo_lang = vals.get("lang.repo", "en")
    if repo_lang == "same":
        repo_lang = lang
    stacks = {s["id"]: s for s in load_stacks()}
    repos = _repos_ctx(scan, vals, lang)
    no_ai = vals.get("security.ai_presence", "no") == "no"
    root_is_git = bool(scan.get("root_is_git"))
    hide_claude = root_is_git and (no_ai or vals.get("security.push_claude") == "no")
    # the digest outlives its sources: documents may have been integrated and removed since
    docs_mode = vals.get("docs.mode", "skip") if scan.get("docs_found") or vals.get("docs.digest") else "skip"
    docs_cleanup = vals.get("docs.cleanup", "keep") if docs_mode == "synthesize" and scan.get("docs_outside") else "keep"
    outside = [o["dir"] for o in (scan.get("docs") or {}).get("outside_repo_dirs", [])]
    scaffold = [scaffold_part(stacks, vals, role, lang) for role in vals.get("scaffold.roles") or []] if vals.get("scaffold.mode") == "scaffold" else []
    ctx = {
        "_flat": dict(vals),
        "a": unflatten(vals),
        "scan": scan,
        "keel": {"version": plugin_version()},
        "today": now().strftime("%Y-%m-%d"),
        "now": now().strftime("%Y-%m-%d %H:%M"),
        "lang": lang,
        "vi": lang == "vi",
        "lang_name": LANG_NAMES[lang][lang],
        "repo_lang": repo_lang,
        "repo_lang_name": LANG_NAMES[lang].get(repo_lang, repo_lang),
        "style": vals.get("lang.style", "concise"),
        "project_name": scan.get("root_name"),
        "repos": repos,
        "repo_count": len(repos),
        "multi_repo": len(repos) > 1,
        "docs_dir": _docs_dir(scan, vals, docs_cleanup, outside),
        "docs": _docs_ctx(scan, vals, docs_mode, docs_cleanup, outside),
        "git": _git_ctx(scan, vals, repos),
        "tickets": _tickets_ctx(vals),
        "context": {
            "summary": vals.get("context.summary"),
            "links": vals.get("context.links"),
            "glossary": vals.get("context.glossary"),
            "relations": vals.get("repos.relations"),
        },
        "docker": {
            "enabled": vals.get("docker.enabled") == "yes",
            "files": scan.get("docker", {}).get("files", []),
            "services": scan.get("docker", {}).get("services", []),
            "commands": vals.get("docker.commands"),
        },
        "arch": {
            "mode": vals.get("arch.mode", "none"),
            "enabled": vals.get("arch.mode") in ("draft", "skeleton"),
            "body": vals.get("arch.body"),
            "adr": vals.get("arch.adr") == "yes",
        },
        "security": {
            "no_ai": no_ai,
            "hide_claude": hide_claude,
            "sudo": vals.get("security.sudo", "no"),
            "env_strict": vals.get("security.env_allowed") == "strict",
            "precommit": vals.get("security.precommit") == "yes",
            "env_files": scan.get("env_files", []),
        },
        "agents": _agents_ctx(vals),
        "codemap": _codemap_ctx(vals, scan.get("python_cmd", "python3")),
        "workflow": _workflow_ctx(vals),
        "conventions": {
            "common": vals.get("conventions.common"),
            "any": any(r["conventions"] for r in repos) or bool(vals.get("conventions.common")),
        },
        "scaffold": scaffold,
        "scaffold_enabled": bool(scaffold),
        "plugins": plugin_list(scan, vals, stacks),
        "skill_imports": skill_imports(vals),
        "legacy": _legacy_ctx(scan, vals),
        "vendor": _vendor_ctx(vals),
        "python": scan.get("python_cmd", "python3"),
    }
    return ctx


def _codemap_ctx(vals, python):
    cmd = f"{python} .claude/keel/codemap/codemap.py"
    return {
        "enabled": vals.get("agents.codemap") == "graphify",
        "cmd": cmd,
        "hint": f"**Code map first.** When the question names a function, class, hook or component, your first command is "
                f"`{cmd} callers NAME` (also `callees NAME`, `def NAME`, `outline FILE`; `Class.method` or `file.py:name` picks "
                "one of several). It already includes a whole-word text search of every repository, so do not grep the same name "
                "again: open the lines it lists, including those under \"Only found by text search\" (calls the graph could not "
                "resolve). Use Grep for everything else: other spellings, strings, routes, config. An empty answer is not proof.",
    }


def stack_permissions(scan, ctx):
    stacks = {s["id"]: s for s in load_stacks()}
    allow, ask = [], []
    pairs = [(r.get("stack"), r.get("package_manager")) for r in scan.get("repos", [])]
    pairs += [(s["stack"], s.get("pm")) for s in ctx.get("scaffold", [])]
    for sid, pm in pairs:
        st = stacks.get(sid)
        if not st:
            continue
        pm = pm or (st.get("package_managers") or [{}])[0].get("id")
        allow += [fill(x, pm) for x in st.get("permissions", {}).get("allow", [])]
        ask += [fill(x, pm) for x in st.get("permissions", {}).get("ask", [])]
    return allow, ask
