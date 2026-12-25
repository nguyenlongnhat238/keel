"""Specialist subagents: one engineer per stack found in the project, plus quality, security and database experts.

Their prompts combine a stack knowledge pack (templates/expertise/<stack>.md) with this project's real paths, commands,
libraries, versions and convention files.
"""
import re

from .facts import KEY_DEPS
from .util import TEMPLATES, read_text

GROUPS = ("engineers", "quality", "security", "database")
DB_IMAGES = re.compile(r"(^|/)(postgres|postgis|mysql|mariadb|mongo|mssql|timescaledb|cockroach|clickhouse)", re.I)


def _pack(stack_id):
    text = read_text(TEMPLATES / "expertise" / f"{stack_id}.md")
    if not text:
        return None, None
    m = re.search(r"### Traps that reach production\n(.*?)(?=\n### |\Z)", text, re.S)
    return text.strip(), m.group(1).strip() if m else ""


def build(ctx):
    chosen = ctx["_flat"].get("agents.experts") or []
    chosen = [chosen] if isinstance(chosen, str) else chosen
    on = {g: g in chosen and ctx["agents"]["enabled"] for g in GROUPS}
    facts = {r["path"]: r for r in ctx["facts"]["repos"]}
    line = {p: {x["k"]: x["v"] for x in r["lines"]} for p, r in facts.items()}
    by_stack = {}
    parts = [(r.get("stack"), r.get("stack_name"), dict(
        path=r["path"], conventions_file=r["conventions_file"], commands_list=r["commands_list"],
        libs=line.get(r["path"], {}).get("libs"), versions=line.get(r["path"], {}).get("versions"))) for r in ctx["repos"]]
    known = {p[2]["path"] for p in parts}
    parts += [(s["stack"], s.get("stack_name") or s["stack"], dict(path=s["name"], conventions_file=None, commands_list=[], libs=None, versions=None))
              for s in ctx.get("scaffold", []) if s.get("name") not in known]
    for stack, name, repo in parts:
        pack, traps = _pack(stack) if stack else (None, None)
        if pack:
            e = by_stack.setdefault(stack, {"id": f"{stack}-engineer", "stack": stack, "stack_name": name, "repos": [], "pack": pack, "traps": traps})
            e["repos"].append(repo)
    engineers = list(by_stack.values())
    for e in engineers:
        e["paths"] = ", ".join(f"`{r['path']}/`" if r["path"] != "." else "this repository" for r in e["repos"])
    db = []
    for p, r in facts.items():
        if r["libs"].get("database"):
            db.append(f"`{p}` uses {', '.join(r['libs']['database'])}" + (f"; migrations in {', '.join(f'`{m}`' for m in r['migrations'])}" if r["migrations"] else ""))
    db += [f"compose service `{s['name']}`: {s['image']}" for s in ctx["facts"]["services"] if s["image"] and DB_IMAGES.search(s["image"])]
    db += [f"`{s['name']}` (new): {s['db']}" + (f" with {s['orm']}" if s.get("orm") and s["orm"] != "none" else "")
           for s in ctx.get("scaffold", []) if s.get("db") and s["db"] != "none"]
    return {"experts": on, "engineers": engineers if on["engineers"] else [], "db_facts": db}


def has_database(root, repos, docker_files):
    """Cheap check for the question bank: is a database specialist worth offering?"""
    from .facts import _deps, services
    from pathlib import Path
    dbs = set(KEY_DEPS["database"])
    return any(_deps(Path(root) / r["path"]) & dbs for r in repos) or any(
        s["image"] and DB_IMAGES.search(s["image"]) for s in services(root, docker_files))
