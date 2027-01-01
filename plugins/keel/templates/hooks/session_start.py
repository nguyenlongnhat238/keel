#!/usr/bin/env python3
"""SessionStart hook: print brief project context and save a snapshot for stop_reminder."""
import json
import os
import sys
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402


def first_heading(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("# "):
                    return line[2:].strip()
    except OSError:
        pass
    return ""


def last_h2(path):
    last = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("## "):
                    last = line.strip()
    except OSError:
        pass
    return last


def old_git_hook(project, repo):
    """The repo's pre-commit hook when it is a keel one from before `.claude/keel/`: each clone has its own copy."""
    if not os.path.isfile(os.path.join(project, ".claude/keel/hooks/git-pre-commit.sh")):
        return None
    rc, out = lib.git(repo, "rev-parse", "--git-path", "hooks/pre-commit")
    hook = os.path.join(repo, out.strip())
    try:
        with open(hook, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    return hook if rc == 0 and "Installed by /keel:setup" in text and ".claude/keel/hooks" not in text else None


def backlog(cfg, project, show=3):
    """One line about the work that waits, most urgent first."""
    try:
        idx = lib.open_index(project)
        found = idx.find(kind="backlog", limit=show) if idx else None
    except Exception:
        return []
    if not found or not found["hits"]:
        return []
    items = "; ".join("%s %s" % (h["path"], h["title"][:80]) for h in found["hits"])
    return [lib.t(cfg, "ss_backlog", n=found["total"], items=items + ("; …" if found["total"] > show else ""))]


def team(cfg, project, after=12):
    """One line when the exchange with the team's database has failed for hours: it runs in the background, so nobody would notice."""
    memdb = os.path.join(project, ".claude/keel/memdb")
    if not os.path.isfile(os.path.join(memdb, "keel_team.py")):
        return []
    try:
        sys.path.insert(0, memdb)
        import keel_team
        import time
        local = keel_team.Local(project)
        hours = int((time.time() - float(local.get("failing_since") or time.time())) // 3600)
        n = len(local.waiting()) if hours >= after else 0
    except Exception:
        return []
    return [lib.t(cfg, "ss_team", h=hours, n=n, cmd="keel_team.py")] if n else []


def context(cfg, project):
    ss = cfg["session_start"]
    out = [lib.t(cfg, "ss_date", d=datetime.date.today().isoformat())]
    for name, path in lib.repo_paths(cfg, project):
        if not lib.is_git_repo(path):
            continue
        rc, br = lib.git(path, "rev-parse", "--abbrev-ref", "HEAD")
        branch = br.strip() if rc == 0 else "(no commits)"
        n = len([l for l in lib.git(path, "status", "--porcelain", *lib.CACHE_EXCLUDE)[1].splitlines() if l.strip()])
        ab = ""
        rc, cnt = lib.git(path, "rev-list", "--left-right", "--count", "@{u}...HEAD")
        if rc == 0 and len(cnt.split()) == 2:
            behind, ahead = cnt.split()
            ab = ", ahead %s / behind %s" % (ahead, behind)
        out.append(lib.t(cfg, "ss_repo", name=name, branch=branch, n=n, ab=ab))
        hook = old_git_hook(project, path)
        if hook:
            out.append(lib.t(cfg, "ss_old_hook", name=name, hook=lib.slashes(os.path.relpath(hook, project))))
    mdir = os.path.join(project, ss["memories_dir"])
    names = sorted(lib._memfiles(mdir), reverse=True)[:int(ss.get("max_memories", 3))]
    if names:
        out.append(lib.t(cfg, "ss_memories"))
        for nm in names:
            h = first_heading(os.path.join(mdir, nm))
            out.append("- %s%s" % (os.path.join(ss["memories_dir"], nm), ": " + h if h else ""))
    h = last_h2(os.path.join(project, ss["worklog"]))
    if ss.get("history_db"):  # db mode: recent memories and the last worklog line live in the history database
        mems, wl = lib.db_recent(os.path.join(project, ss["history_db"]), int(ss.get("max_memories", 3)))
        if mems:
            out.append(lib.t(cfg, "ss_memories"))
            out += ["- db:%s %s: %s" % m for m in mems]
        h = ("## " + wl) if wl else h
    if h:
        out.append(lib.t(cfg, "ss_worklog", h=h))
    out += backlog(cfg, project) + team(cfg, project)
    return out[:40]


def main():
    try:
        project = lib.project_dir()
        cfg = lib.load_config(project)
        try:
            data = json.load(sys.stdin)
        except ValueError:
            data = {}
        sid = lib.safe_sid((data or {}).get("session_id"))
        lib.drop_forwarders(project)
        if cfg["session_start"].get("enabled", True):
            try:
                print("\n".join(context(cfg, project)))
            except Exception:
                pass
        snap = lib.take_snapshot(cfg, project, "session_start")
        with open(os.path.join(lib.cache_dir(project), "session-%s.json" % sid), "w", encoding="utf-8") as f:
            json.dump(snap, f)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
