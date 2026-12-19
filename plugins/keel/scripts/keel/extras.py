"""scaffold-plan, presets, preinstall-check."""
import os
import re
import shutil
from pathlib import Path

from .context import build_context
from .questions import expand, load_bank, update_phase_status
from .scan import fill, load_stacks
from .state import load_answers, save_answers
from .util import read_json, write_json

PROJECT_SPECIFIC = re.compile(r"^(repos\.|context\.|scaffold\.[^.]+\.name$|git\.identity|tickets\.details|docker\.commands|"
                              r"arch\.body|conventions\.(common)?$|conventions\.common)")


def scaffold_plan(root, scan):
    answers = load_answers(root)
    ctx = build_context(scan, answers)
    stacks = {s["id"]: s for s in load_stacks()}
    root = Path(root)
    mono = answers["values"].get("scaffold.layout") == "mono"
    mono_dir = "monorepo"
    steps, problems = [], []
    if mono:
        steps.append({"cwd": ".", "cmd": f"mkdir -p {mono_dir}/apps && git -C {mono_dir} init -b {ctx['git']['main']}",
                      "why": "monorepo root"})
    for s in ctx["scaffold"]:
        st = stacks.get(s["stack"])
        name = re.sub(r"[^\w.-]", "-", s["name"])
        parent = f"{mono_dir}/apps" if mono else "."
        target = root / parent / name
        if target.exists() and any(target.iterdir()):
            problems.append(f"{os.path.relpath(target, root)} exists and is not empty; generator skipped")
            continue
        if not st:
            problems.append(f"{s['role']}: custom stack '{s['stack']}' has no generator; scaffold manually")
            continue
        sc = st["scaffold"]
        missing = [b for b in sc.get("requires", []) if not shutil.which(b)]
        pm = s.get("pm") or (st.get("package_managers") or [{}])[0].get("id")
        gen = fill(sc["generator"], pm).replace("{{name}}", name)
        steps.append({"cwd": parent, "cmd": gen, "requires_missing": missing, "role": s["role"], "stack": st["id"]})
        for p in sc.get("post", []):
            steps.append({"cwd": f"{parent}/{name}", "cmd": fill(p, pm).replace("{{name}}", name), "role": s["role"]})
        if not mono:
            base = ctx["git"]["base"]
            main = ctx["git"]["main"]
            git = f"git init -b {main} && git add -A && git commit -m \"chore: initial scaffold\""
            if base != main:
                git += f" && git branch {base}"
            steps.append({"cwd": f"{parent}/{name}", "cmd": git, "role": s["role"],
                          "note": "commit uses your git identity; skip if you prefer to commit yourself"})
        if sc.get("notes"):
            steps.append({"cwd": None, "cmd": None, "note": f"{st['name']}: {sc['notes']}"})
    return {"layout": "mono" if mono else "multi", "steps": steps, "problems": problems,
            "after": "run `setupctl scan` again, then answer the repos phase (conventions are derived from the new code)"}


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
