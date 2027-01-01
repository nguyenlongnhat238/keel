"""scaffold-plan, presets, preinstall-check."""
import os
import re
import shlex
import shutil
from pathlib import Path

from .context import build_context
from .questions import expand, load_bank, update_phase_status
from .scan import fill, has_code, load_stacks, pmx
from .state import load_answers, save_answers
from .util import read_json, rel_path, write_json

PROJECT_SPECIFIC = re.compile(r"^(repos\.|context\.|scaffold\.[^.]+\.name$|git\.identity|tickets\.details|docker\.commands|"
                              r"arch\.body|conventions\.(common)?$|conventions\.common)")


def _render(cmd, vars_):
    out = cmd
    for k, v in vars_.items():
        out = out.replace("{{" + k + "}}", str(v))
    return re.sub(r"\s{2,}", " ", out).strip()


def _venv_ok():
    import importlib.util
    return importlib.util.find_spec("ensurepip") is not None


def _uniq(xs):
    return list(dict.fromkeys(x for x in xs if x))


def scaffold_plan(root, scan):
    """Concrete, reviewable steps for every planned part: generator, runtime pin, packages chosen in the answers,
    structure folders. Starter code (`starter`) and the first commit (`finish`) come after the steps have run."""
    answers = load_answers(root)
    ctx = build_context(scan, answers)
    stacks = {s["id"]: s for s in load_stacks()}
    root = Path(root)
    mono = answers["values"].get("scaffold.layout") == "mono"
    mono_dir = "monorepo"
    steps, starter, finish, problems = [], [], [], []
    if mono:
        steps.append({"cwd": ".", "cmd": f"mkdir -p {mono_dir}/apps && git -C {mono_dir} init -b {ctx['git']['main']}",
                      "why": "monorepo root"})
    for s in ctx["scaffold"]:
        st = stacks.get(s["stack"])
        name = re.sub(r"[^\w.-]", "-", Path(s["name"]).name)
        parent = f"{mono_dir}/apps" if mono else (str(Path(s["name"]).parent) if "/" in s["name"] else ".")
        target = root / parent / name
        into_existing = target.is_dir() and any(target.iterdir())
        if into_existing and has_code(target):
            problems.append(f"{rel_path(target, root)} already has code; generator skipped")
            continue
        if not st:
            problems.append(f"{s['role']}: custom stack '{s['stack']}' has no generator; scaffold it manually, "
                            "then re-run setup")
            continue
        sc = st["scaffold"]
        pm = s["pm"]
        pmdef = {p["id"]: p for p in st.get("package_managers", [])}.get(pm, {})
        vars_ = dict(sc.get("vars", {}), name=name, pm=pm or "", pmx=pmx(pm), runtime=s.get("runtime") or "")
        ver = next((v for v in sc.get("versions", []) if v["id"] == s.get("version")), None)
        vars_.update((ver or {}).get("vars", {}))
        libs = [x for x in sc.get("libraries", []) if x["id"] in s.get("libs", [])]
        for x in libs:
            vars_.update(x.get("vars", {}))
        vars_.setdefault("fw_spec", "")
        base = f"{parent}/.keel-scaffold" if into_existing else parent  # generators need a new folder
        part = os.path.normpath(f"{base}/{name}")
        gen = sc.get("generators", {}).get(pm) or sc.get("generator")
        missing = [b for b in sc.get("requires", []) if not shutil.which(b)]
        if pm and pm != "pip" and not shutil.which(pm) and pm not in missing:
            missing.append(pm)
        if pm == "pip" and not _venv_ok():
            missing.append("python3-venv (ensurepip)")
        if into_existing:
            gen = "mkdir -p .keel-scaffold && cd .keel-scaffold && " + gen
        steps.append({"cwd": os.path.normpath(parent), "cmd": _render(gen, vars_), "requires_missing": missing,
                      "role": s["role"], "stack": st["id"], "why": f"{st['name']} generator"})
        if sc.get("runtime_cmd") and s.get("runtime"):
            steps.append({"cwd": part, "cmd": _render(sc["runtime_cmd"], vars_), "role": s["role"], "why": "pin runtime"})
        if pm == "pip" and s.get("runtime"):
            problems.append(f"{name}: pip uses the system python3; pick uv to get Python {s['runtime']} exactly")
        for c in sc.get("post", []):
            steps.append({"cwd": part, "cmd": _render(c, vars_), "role": s["role"]})
        deps = [_render(x, vars_) for x in sc.get("framework_deps", [])]
        dev = [_render(x, vars_) for x in sc.get("framework_dev", [])]
        for key in ("orm", "db", "test", "linter", "api", "auth"):
            add = sc.get("adds", {}).get(f"{key}:{s.get(key)}") or {}
            deps += add.get("deps", [])
            dev += add.get("dev", [])
        for x in libs:
            deps += x.get("deps", [])
            dev += x.get("dev", [])
        deps = _uniq(deps + s.get("libs_extra", []))
        dev = [d for d in _uniq(dev) if d not in deps]
        if s.get("libs_rejected"):
            problems.append(f"{name}: ignored package names that do not look valid: {', '.join(s['libs_rejected'])}")
        if deps and pmdef.get("add"):
            steps.append({"cwd": part, "cmd": f"{pmdef['add']} " + " ".join(shlex.quote(d) for d in deps),
                          "role": s["role"], "why": "libraries from your answers"})
        if dev and pmdef.get("add_dev"):
            steps.append({"cwd": part, "cmd": f"{pmdef['add_dev']} " + " ".join(shlex.quote(d) for d in dev),
                          "role": s["role"], "why": "dev tools from your answers"})
        if (deps or dev) and pmdef.get("after_add"):
            steps.append({"cwd": part, "cmd": pmdef["after_add"], "role": s["role"]})
        for x in libs:
            for c in x.get("cmds", []):
                steps.append({"cwd": part, "cmd": _render(c, vars_), "role": s["role"], "why": x.get("label")})
        dirs = sc.get("dirs", {}).get(s.get("structure")) or []
        if dirs:
            steps.append({"cwd": part, "cmd": "mkdir -p " + " ".join(shlex.quote(d) for d in dirs), "role": s["role"],
                          "why": f"structure: {s.get('structure')}"})
        if into_existing:
            steps.append({"cwd": os.path.normpath(parent),
                          "cmd": f"cp -Rn .keel-scaffold/{name}/. {shlex.quote(name)}/ && rm -rf .keel-scaffold",
                          "role": s["role"], "why": f"merge into the existing {name}/ without overwriting its files"})
        final = os.path.normpath(f"{parent}/{name}")
        cmds = {k: fill(v, pm) for k, v in (st.get("commands") or {}).items() if v}
        starter.append({"part": name, "path": final, "role": s["role"], "stack": st["name"], "language": st["language"],
                        "runtime": s.get("runtime"), "version": s.get("version_label"), "structure": s.get("structure"),
                        "dirs": dirs, "orm": s.get("orm"), "db": s.get("db"), "api": s.get("api"), "auth": s.get("auth"),
                        "test": s.get("test"), "linter": s.get("linter"),
                        "libraries": [x.get("label", x["id"]) for x in libs] + s.get("libs_extra", []),
                        "docker": s.get("docker"), "commands": cmds, "notes": sc.get("notes"),
                        "convention_hints": st.get("convention_hints", [])})
        if not mono:
            main, base_br = ctx["git"]["main"], ctx["git"]["base"]
            if (target / ".git").exists():
                git = "git add -A && git commit -m \"chore: initial scaffold\""
            else:
                git = f"git init -b {main} && git add -A && git commit -m \"chore: initial scaffold\""
                if base_br != main:
                    git += f" && git branch {base_br}"
            finish.append({"cwd": final, "cmd": git, "role": s["role"],
                           "note": "uses your git identity; skip if you prefer to commit yourself"})
    if mono and starter:
        finish.append({"cwd": mono_dir, "cmd": "git add -A && git commit -m \"chore: initial scaffold\""})
    return {"layout": "mono" if mono else "multi", "steps": steps, "starter": starter, "finish": finish,
            "docker": (ctx["scaffold"][0].get("docker") if ctx["scaffold"] else None), "problems": problems,
            "after": "1) run steps  2) write starter code per `starter` and run its test/lint commands  "
                     "3) run `finish` (commit) after confirmation  4) `scan` again, then the repos phase derives "
                     "conventions from the new code"}


def export_preset(root, path):
    answers = load_answers(root)
    vals = {k: v for k, v in answers["values"].items() if not PROJECT_SPECIFIC.match(k)}
    data = {"keel_preset": 1, "values": vals}
    write_json(path, data)
    return {"written": str(path), "keys": sorted(vals)}


def load_preset(root, scan, path, mode):
    data = read_json(path)
    if not data:
        raise SystemExit(f"cannot read preset {path}")
    vals = data.get("values") or {}
    answers = load_answers(root)
    answers["values"].update(vals)
    if data.get("lang") or vals.get("lang.chat"):
        answers["lang"] = data.get("lang") or vals.get("lang.chat")
    marked = []
    if mode == "from":
        bank = load_bank()
        for ph in bank["phases"]:
            for q, _ in expand(ph, scan, answers):
                if q["key"] in vals:
                    answers["asked"][q["id"]] = True
                    marked.append(q["id"])
    save_answers(root, answers)
    if mode == "from":
        for ph in load_bank()["phases"]:
            update_phase_status(root, scan, ph["id"])
    return {"mode": mode, "loaded_keys": sorted(vals), "marked_answered": marked}


def preinstall_check():
    cfg = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    names = ["keel", "setup", "setup-reset", "setup-status"]
    conflicts = []
    for n in names:
        if (cfg / "skills" / n).exists():
            conflicts.append(f"user skill {cfg / 'skills' / n}")
        if (cfg / "commands" / f"{n}.md").exists():
            conflicts.append(f"user command {cfg / 'commands' / (n + '.md')}")
    inst = read_json(cfg / "plugins" / "installed_plugins.json", {}) or {}
    blob = str(inst)
    if "keel@" in blob:
        conflicts.append("a plugin named keel is already installed (update it instead of installing)")
    return {"config_dir": str(cfg), "conflicts": conflicts, "ok": not conflicts,
            "note": "plugin skills are namespaced (/keel:setup) so they cannot shadow built-ins or user skills"}
