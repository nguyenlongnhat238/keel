#!/usr/bin/env python3
"""UserPromptSubmit hook, so project history is used without anybody asking for it:
- the prompt mentions a ticket (id or link): inject its history and a pointer to the start-task flow;
- otherwise: name the history entries that are clearly about the same topic, if there are any.
Never blocks; silent when there is nothing to say."""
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
            # entries saved with a number carry it as GitHub and GitLab write it
            found.append(m.group(1) if not m.group(1).isdigit() else ("!" if "/merge_requests/" in m.group(0) else "#") + m.group(1))
    for m in KEY_RE.finditer(prompt):
        key = m.group(0)
        if prefixes and m.group(1) not in prefixes:
            continue
        if not prefixes and m.group(1) in NOT_TICKETS:
            continue
        found.append(key)
    return list(dict.fromkeys(found)), list(dict.fromkeys(links))


def open_index(project):
    memdb = os.path.join(project, ".claude", "keel", "memdb")
    if not os.path.isfile(os.path.join(memdb, "keel_memdb.py")):
        return None
    sys.path.insert(0, memdb)
    import keel_memdb  # noqa
    return keel_memdb.Index(project)


def show(h):
    return f"- [{h['id']}] {h['kind']} · {h['date'] or '?'} · {h['path']}: {h['title'][:160]}"


def history_memdb(project, ticket, limit):
    try:
        idx = open_index(project)
        return None if idx is None else [show(h) for h in idx.search(ticket=ticket, limit=limit)]
    except Exception:
        return None


def recall(project, cfg, prompt, sid):
    """History on the same topic as the prompt; each entry is named once per session."""
    if not cfg["history_recall"].get("enabled") or prompt.lstrip().startswith("/"):
        return []
    idx = open_index(project)
    limit = int(cfg["history_recall"].get("max_hits", 3))
    found = idx.related(prompt, limit * 3) if idx else []
    if not found:
        return []
    path = os.path.join(lib.cache_dir(project), "recall-%s.json" % sid)
    try:
        with open(path) as f:
            seen = set(json.load(f))
    except (OSError, ValueError):
        seen = set()
    key = {h["id"]: "%s#%s" % (h["path"], h["title"]) for h in found}  # row ids change when a file is indexed again
    new = [h for h in found if key[h["id"]] not in seen][:limit]
    if new:
        with open(path, "w") as f:
            json.dump(sorted(seen | {key[h["id"]] for h in new}), f)
    return [lib.t(cfg, "hr_hits")] + [show(h) for h in new] if new else []


def history_grep(project, ticket, cfg, limit):
    out = []
    tc = cfg["ticket_context"]
    whole = re.compile(r"(?<![\w-])%s(?!\d)" % re.escape(ticket))  # LMS-4 is not LMS-41
    for d in tc["history_dirs"]:
        root = os.path.join(project, d)
        for dp, _, files in os.walk(root):
            for fn in sorted(files, reverse=True):
                p = os.path.join(dp, fn)
                if fn.endswith(".md") and whole.search(_read(p)):
                    out.append(f"- {os.path.relpath(p, project)}")
    wl = os.path.join(project, tc["worklog"])
    for line in _read(wl).splitlines():
        if line.startswith("## ") and whole.search(line):
            out.append(f"- {tc['worklog']}: {line[3:].strip()}")
    return out[-limit:]


def _read(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(500_000)
    except OSError:
        return ""


def emit(lines):
    if lines:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": "\n".join(lines)}}, ensure_ascii=False))


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    try:
        project = lib.project_dir()
        cfg = lib.load_config(project)
        tc = cfg["ticket_context"]
        prompt, sid = str(data.get("prompt") or ""), lib.safe_sid(data.get("session_id"))
        tickets, links = find_tickets(prompt, set(tc.get("prefixes") or [])) if tc.get("enabled", True) else ([], [])
        if not tickets and not links:
            emit(recall(project, cfg, prompt, sid))
            return 0
        # once per ticket per session: later prompts about the same ticket stay quiet
        seen_path = os.path.join(lib.cache_dir(project), "tickets-%s.json" % sid)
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
        emit(lines)
    except Exception:
        pass  # context helper only: never block the prompt
    return 0


if __name__ == "__main__":
    sys.exit(main())
