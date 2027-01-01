#!/usr/bin/env python3
"""setupctl — deterministic backend for /keel:setup, /keel:setup-reset, /keel:setup-status.

All commands print JSON. Commands that take structured input read it from stdin, as plain text (see _answers and
_decisions) or as JSON. Plain text is what the skills use: Claude Code asks before running any command that contains {".
Usage: python3 setupctl.py <command> [--root DIR] [options]
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from keel import extras, ops, questions  # noqa: E402
from keel.scan import scan  # noqa: E402
from keel.state import load_answers, load_state, save_answers, state_exists, was_applied  # noqa: E402
from keel.util import emit, plugin_version, utf8_streams  # noqa: E402


KINDS = {"answer": "answers", "choices": "answers", "note": "notes", "text": "texts", "skip": "skip"}
MARKER = re.compile(r"^@@ ([A-Za-z]+) (.+?)\s*$")
DECISIONS = ("keep", "new", "merge", "rename", "skip", "replace")


def _stdin(parse):
    data = sys.stdin.read()
    if not data.strip():
        return {}
    if not data.lstrip().startswith("{"):
        return parse(data)
    try:
        return json.loads(data)
    except json.JSONDecodeError as e:
        raise SystemExit(f"stdin is not valid JSON: {e}")


def _answers(data):
    """Sections `@@ answer|choices|note|text <id>` followed by their content, and `@@ skip <id>`.
    choices = one label per line, for questions with several answers."""
    out, sections = {}, []
    for line in data.splitlines():
        m = MARKER.match(line)
        if m and m.group(1) not in KINDS:
            raise SystemExit(f"stdin: unknown section '{line}'; use one of: {', '.join(KINDS)}")
        if m:
            sections.append((m.group(1), m.group(2), []))
        elif sections:
            sections[-1][2].append(line)
        elif line.strip():
            raise SystemExit("stdin: expected a line like '@@ answer <id>' first")
    for kind, key, lines in sections:
        body = "\n".join(lines).strip("\n")
        if kind == "skip":
            if body.strip():
                raise SystemExit(f"stdin: '@@ skip {key}' takes no content")
            out.setdefault("skip", []).append(key)
            continue
        if kind in ("answer", "choices") and not body.strip():
            raise SystemExit(f"stdin: '@@ {kind} {key}' is empty; use '@@ skip {key}' for the default")
        group = out.setdefault(KINDS[kind], {})
        if key in group:
            raise SystemExit(f"stdin: {key} is given twice")
        group[key] = [x.strip() for x in lines if x.strip()] if kind == "choices" else body
    return out


def _decisions(data):
    """One `<decision> <file>` per line."""
    out = {}
    for line in data.splitlines():
        if line.strip():
            word, _, dest = line.strip().partition(" ")
            if word not in DECISIONS or not dest.strip():
                raise SystemExit(f"stdin: '{line}' is not '<decision> <file>'; decisions: {', '.join(DECISIONS)}")
            out[dest.strip()] = word
    return out


def _parser():
    p = argparse.ArgumentParser(prog="setupctl")
    p.add_argument("--root", default=os.getcwd())
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version")
    sub.add_parser("scan")
    sub.add_parser("status")
    sub.add_parser("validate")
    sub.add_parser("preinstall-check")
    sub.add_parser("legacy", help="inventory of a previous Claude/AI setup + git history of it")
    sp = sub.add_parser("pre-backup", help="copy an existing non-keel .claude/ to .claude.bk-<ts>/ before setup")
    sp.add_argument("--yes", action="store_true")
    sub.add_parser("docs", help="inventory of the source's own documentation, most important first")
    sp = sub.add_parser("doc-text", help="plain text of a doc (md/txt/rst/docx/pptx/xlsx)")
    sp.add_argument("path")
    sp.add_argument("--max", type=int, default=60000)
    sp = sub.add_parser("docs-cleanup", help="move/delete a root docs folder that is outside every repo (backup first)")
    sp.add_argument("--mode", choices=["move", "delete"], required=True)
    sp.add_argument("--dir", nargs="+", required=True)
    sp.add_argument("--yes", action="store_true")
    sp = sub.add_parser("tidy", help="after apply: history files -> database, integrated .claude documents removed (backup first)")
    sp.add_argument("--auto", action="store_true", help="remove only what a pre-setup backup holds and git does not track")
    sp.add_argument("--yes", action="store_true", help="the user confirmed the removal")
    sp = sub.add_parser("skill-import", help="copy a marketplace plugin's skills into .claude/skills (dry run without --yes)")
    sp.add_argument("name", help="plugin or plugin@marketplace")
    sp.add_argument("--only", nargs="+")
    sp.add_argument("--yes", action="store_true")
    sp = sub.add_parser("skill-update", help="bring imported skills to their source's current version (dry run without --yes)")
    sp.add_argument("name")
    sp.add_argument("--yes", action="store_true")
    sub.add_parser("updates", help="keel and the tools it uses: installed, newest, what changed (reads public pages)")
    sp = sub.add_parser("graphify-update", help="install a graphify version, test the code map with it, go back if it fails (dry run without --yes)")
    sp.add_argument("--version")
    sp.add_argument("--yes", action="store_true")
    sub.add_parser("gaps", help="what the source can still tell: empty sections, links, undocumented facts")
    sub.add_parser("phases")
    sub.add_parser("whats-new", help="after a plugin update: only the questions that are new for this setup")
    sp = sub.add_parser("next-phase")
    sp.add_argument("--include-deferred", action="store_true")
    sp = sub.add_parser("questions")
    sp.add_argument("--phase", required=True)
    sp = sub.add_parser("answer", help="stdin: @@ sections, or {answers:{qid:label}, notes:{}, texts:{key:text}, skip:[qid]}")
    sp.add_argument("--phase", required=True)
    sp = sub.add_parser("quick", help="the questions of a quick setup; --answers: stdin as for `answer`, then defaults for all the others")
    sp.add_argument("--answers", action="store_true")
    sp = sub.add_parser("set-lang")
    sp.add_argument("lang", choices=["vi", "en"])
    sp = sub.add_parser("phase-reset")
    sp.add_argument("--phase", required=True, nargs="+")
    sp.add_argument("--only-deferred", action="store_true")
    sp = sub.add_parser("autofill")
    sp.add_argument("--phase", nargs="*")
    sp = sub.add_parser("plan")
    sp.add_argument("--out")
    sp = sub.add_parser("apply", help="stdin: lines `keep|new|merge|rename|skip|replace <file>`, or {file: decision}")
    sp.add_argument("--staging", required=True)
    sp = sub.add_parser("reset")
    sp.add_argument("--yes", action="store_true", help="actually delete (default: dry run)")
    sp.add_argument("--include-workdata", action="store_true")
    sub.add_parser("backups")
    sp = sub.add_parser("restore")
    sp.add_argument("ts")
    sp.add_argument("--yes", action="store_true")
    sub.add_parser("scaffold-plan")
    sp = sub.add_parser("export-preset")
    sp.add_argument("path")
    sp = sub.add_parser("load-preset")
    sp.add_argument("path")
    sp.add_argument("--mode", choices=["preset", "from"], default="preset")
    return p


def cmd_version(root, a):
    return {"keel": plugin_version()}


def cmd_preinstall_check(root, a):
    return extras.preinstall_check()


def cmd_updates(root, a):
    from keel import updates
    return updates.check(root)


def cmd_graphify_update(root, a):
    from keel import updates
    return updates.graphify_update(root, a.version, dry_run=not a.yes)


def cmd_skill_update(root, a):
    from keel import skillimport
    from keel.state import save_state
    st = load_state(root)
    res = skillimport.update(root, st, a.name, dry_run=not a.yes)
    if a.yes:
        save_state(root, st)
    return res


def cmd_scan(root, a, sc):
    out = dict(sc)
    out["setup_exists"] = state_exists(root)
    out["legacy"] = {k: v for k, v in sc["legacy"].items() if k != "sources"}  # details: `legacy`
    out["docs"] = {k: v for k, v in sc["docs"].items() if k != "items"}  # details: `docs`
    from keel import legacy as lg
    out["pre_backup"] = lg.pre_backup_info(root, was_applied(root))
    return out


def cmd_pre_backup(root, a, sc):
    from keel import legacy as lg
    if not lg.pre_backup_info(root, was_applied(root))["suggested"]:
        return {"skipped": "no existing .claude/ that keel did not create"}
    return lg.pre_backup(root, dry_run=not a.yes)


def cmd_docs(root, a, sc):
    return {"items": sc["docs"]["items"], "outside_repo_dirs": sc["docs"]["outside_repo_dirs"],
            "sensitive": sc["docs"]["sensitive"],
            "note": "Read text/PDF with Read; office files with doc-text. Never copy personal data, prices or "
                    "bank details from sensitive docs into .claude unless the user asks."}


def cmd_doc_text(root, a, sc):
    from keel import docsrc
    path = a.path if os.path.isabs(a.path) else os.path.join(root, a.path)
    return docsrc.extract_text(path, a.max)


def cmd_docs_cleanup(root, a, sc):
    from keel import docsrc
    allowed = {o["dir"] for o in sc["docs"]["outside_repo_dirs"]}
    bad = [d for d in a.dir if d not in allowed]
    if bad:
        raise SystemExit(f"refused: {bad} is not a docs folder outside every repository")
    st = load_state(root)
    res = docsrc.cleanup(root, a.mode, a.dir, st, dry_run=not a.yes)
    if a.yes:
        from keel.state import save_state
        save_state(root, st)
    return res


def cmd_tidy(root, a, sc):
    from keel import tidy
    from keel.state import save_state
    st = load_state(root)
    res = tidy.run(root, st, "yes" if a.yes else "auto" if a.auto else "dry")
    if (a.yes or a.auto) and not res.get("nothing_to_do"):
        save_state(root, st)
    return res


def cmd_skill_import(root, a, sc):
    from keel import skillimport
    from keel.state import save_state
    st = load_state(root)
    res = skillimport.run(root, st, a.name, a.only, dry_run=not a.yes)
    if a.yes:
        save_state(root, st)
    return res


def cmd_gaps(root, a, sc):
    from keel import facts
    return facts.gaps(root, sc)


def cmd_legacy(root, a, sc):
    from keel import legacy as lg
    outs, ctx = ops.generate(root, sc)
    return {
        "sources": sc["legacy"]["sources"],
        "history": lg.history(root, sc["repos"]),
        "mode": ctx["legacy"]["mode"],
        "carry": ctx["legacy"]["carry"],
        "will_carry": [{"dest": o["dest"], "from": o["carried_from"]} for o in outs if o.get("carried_from")],
        "collisions": ctx["legacy"].get("collisions", []),
        "note": "Never Read settings.local.json or .env files listed here; names only.",
    }


def cmd_status(root, a, sc):
    return ops.status(root, sc)


def cmd_validate(root, a, sc):
    return ops.validate(root, sc)


def cmd_phases(root, a, sc):
    st = load_state(root)
    return [{"id": pid, "status": st["phases"].get(pid, {}).get("status", "pending")}
            for pid in questions.phase_ids()]


def cmd_next_phase(root, a, sc):
    return {"phase": questions.next_phase(root, sc, a.include_deferred)}


def cmd_whats_new(root, a, sc):
    st = load_state(root)
    return {"from": st.get("template_version"), "to": plugin_version(), "new_questions": questions.whats_new(root, sc)}


def cmd_questions(root, a, sc):
    return questions.next_batch(root, sc, a.phase)


def cmd_answer(root, a, sc):
    return questions.record_answers(root, sc, a.phase, _stdin(_answers))


def cmd_quick(root, a, sc):
    return questions.quick_answers(root, sc, _stdin(_answers)) if a.answers else questions.quick_questions(root, sc)


def cmd_set_lang(root, a, sc):
    ans = load_answers(root)
    ans["lang"] = a.lang
    ans["values"]["lang.chat"] = a.lang
    save_answers(root, ans)
    return {"lang": a.lang}


def cmd_phase_reset(root, a, sc):
    return {pid: questions.reset_phase(root, sc, pid, a.only_deferred) for pid in a.phase}


def cmd_autofill(root, a, sc):
    return {"filled": questions.autofill(root, sc, a.phase or None),
            "defaults_used": load_answers(root)["defaults_used"]}


def cmd_plan(root, a, sc):
    res = ops.plan(root, sc, a.out)
    # keep stdout compact: full detail is in staging/changes.json
    for c in res["changes"]:
        c.pop("contributions", None)
    return res


def cmd_apply(root, a, sc):
    return ops.apply(root, a.staging, _stdin(_decisions))


def cmd_reset(root, a, sc):
    return ops.reset(root, a.include_workdata, dry_run=not a.yes)


def cmd_backups(root, a, sc):
    return ops.list_backups(root)


def cmd_restore(root, a, sc):
    return ops.restore(root, a.ts, dry_run=not a.yes)


def cmd_scaffold_plan(root, a, sc):
    return extras.scaffold_plan(root, sc)


def cmd_export_preset(root, a, sc):
    return extras.export_preset(root, a.path)


def cmd_load_preset(root, a, sc):
    return extras.load_preset(root, sc, a.path, a.mode)


# these do without a scan of the project
NO_SCAN = {
    "version": cmd_version, "preinstall-check": cmd_preinstall_check, "updates": cmd_updates,
    "graphify-update": cmd_graphify_update, "skill-update": cmd_skill_update,
}
COMMANDS = {
    "scan": cmd_scan, "pre-backup": cmd_pre_backup, "docs": cmd_docs, "doc-text": cmd_doc_text, "docs-cleanup": cmd_docs_cleanup,
    "tidy": cmd_tidy, "skill-import": cmd_skill_import, "gaps": cmd_gaps, "legacy": cmd_legacy, "status": cmd_status,
    "validate": cmd_validate, "phases": cmd_phases, "next-phase": cmd_next_phase, "whats-new": cmd_whats_new,
    "questions": cmd_questions, "answer": cmd_answer, "quick": cmd_quick, "set-lang": cmd_set_lang,
    "phase-reset": cmd_phase_reset, "autofill": cmd_autofill, "plan": cmd_plan, "apply": cmd_apply, "reset": cmd_reset,
    "backups": cmd_backups, "restore": cmd_restore, "scaffold-plan": cmd_scaffold_plan, "export-preset": cmd_export_preset,
    "load-preset": cmd_load_preset,
}


def main(argv=None):
    a = _parser().parse_args(argv)
    root = os.path.abspath(a.root)
    return emit(NO_SCAN[a.cmd](root, a) if a.cmd in NO_SCAN else COMMANDS[a.cmd](root, a, scan(root)))


if __name__ == "__main__":
    utf8_streams()
    main()
