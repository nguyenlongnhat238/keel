#!/usr/bin/env python3
"""UserPromptSubmit hook: when the prompt mentions a ticket (id or link), inject related project history and a
pointer to the start-task flow, so Claude does it even without /start-task. Never blocks; silent otherwise."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402

KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9})-(\d{1,7})\b")
NOT_TICKETS = {"UTF", "SHA", "ISO", "RFC", "TLS", "SSL", "AES", "RSA", "HTTP", "MD", "CVE", "GPT", "ES", "PEP",
               "X", "WCAG", "IEEE", "ECMA", "BASE"}
LINK_RES = [
    re.compile(r"https?://[^\s)>\]]+/browse/([A-Z][A-Z0-9]{1,9}-\d+)"),                       # Jira
    re.compile(r"https?://[^\s)>\]]+/(?:issues|work_items|merge_requests|pull)/(\d+)"),       # GitLab / GitHub
    re.compile(r"https?://linear\.app/[^\s)>\]]+/issue/([A-Z][A-Z0-9]{1,9}-\d+)"),            # Linear
]


def find_tickets(prompt, prefixes):
    found, links = [], []
    for r in LINK_RES:
        for m in r.finditer(prompt):
            links.append(m.group(0))
            if not m.group(1).isdigit():
                found.append(m.group(1))
    for m in KEY_RE.finditer(prompt):
        key = m.group(0)
        if prefixes and m.group(1) not in prefixes:
            continue
        if not prefixes and m.group(1) in NOT_TICKETS:
            continue
        found.append(key)
    return list(dict.fromkeys(found)), list(dict.fromkeys(links))


def history_memdb(project, ticket, limit):
    memdb = os.path.join(project, ".claude", "memdb")
    if not os.path.isfile(os.path.join(memdb, "keel_memdb.py")):
        return None
    sys.path.insert(0, memdb)
    try:
        import keel_memdb  # noqa
        return [f"- [{h['id']}] {h['kind']} · {h['date'] or '?'} · {h['path']}: {h['title']}"
                for h in keel_memdb.Index(project).search(ticket=ticket, limit=limit)]
    except Exception:
        return None


def history_grep(project, ticket, cfg, limit):
    out = []
    tc = cfg["ticket_context"]
    for d in tc["history_dirs"]:
        root = os.path.join(project, d)
        for dp, _, files in os.walk(root):
            for fn in sorted(files, reverse=True):
                p = os.path.join(dp, fn)
                if fn.endswith(".md") and ticket in _read(p):
                    out.append(f"- {os.path.relpath(p, project)}")
    wl = os.path.join(project, tc["worklog"])
    for line in _read(wl).splitlines():
        if line.startswith("## ") and ticket in line:
            out.append(f"- {tc['worklog']}: {line[3:].strip()}")
    return out[-limit:]


def _read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(500_000)
    except OSError:
        return ""


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    try:
        project = lib.project_dir()
        cfg = lib.load_config(project)
        tc = cfg["ticket_context"]
        if not tc.get("enabled", True):
            return 0
        tickets, links = find_tickets(str(data.get("prompt") or ""), set(tc.get("prefixes") or []))
        if not tickets and not links:
            return 0
        # once per ticket per session: later prompts about the same ticket stay quiet
        seen_path = os.path.join(lib.cache_dir(project), "tickets-%s.json" % lib.safe_sid(data.get("session_id")))
        try:
            seen = set(json.load(open(seen_path)))
        except (OSError, ValueError):
            seen = set()
        new = [x for x in tickets + links if x not in seen]
        if not new:
            return 0
        with open(seen_path, "w") as f:
            json.dump(sorted(seen | set(new)), f)
        lines = [lib.t(cfg, "tc_head", tickets=", ".join(new))]
        hits = []
        for tk in [t for t in tickets if t in new]:
            h = history_memdb(project, tk, tc["max_hits"])
            hits += h if h is not None else history_grep(project, tk, cfg, tc["max_hits"])
        if tickets:
            lines += [lib.t(cfg, "tc_hits")] + hits[: tc["max_hits"] * 2] if hits else [lib.t(cfg, "tc_none")]
        if os.path.isfile(os.path.join(project, tc["start_task"])):
            lines.append(lib.t(cfg, "tc_guide", skill=tc["start_task"]))
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": "\n".join(lines)}}, ensure_ascii=False))
    except Exception:
        pass  # context helper only: never block the prompt
    return 0


if __name__ == "__main__":
    sys.exit(main())
