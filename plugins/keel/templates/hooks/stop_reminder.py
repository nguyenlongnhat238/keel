#!/usr/bin/env python3
"""Stop hook: once per session, remind Claude to log work if code changed but no
WORKLOG entry / memory file was written (compares against the SessionStart snapshot)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _keel_hooklib as lib  # noqa: E402


def main():
    try:
        project = lib.project_dir()
        cfg = lib.load_config(project)
        sr = cfg["stop_reminder"]
        try:
            data = json.load(sys.stdin)
        except ValueError:
            return 0
        if not isinstance(data, dict) or data.get("stop_hook_active") or not sr.get("enabled", True):
            return 0
        sid = lib.safe_sid(data.get("session_id"))
        cdir = lib.cache_dir(project)
        flag = os.path.join(cdir, "reminded-%s" % sid)
        snap_path = os.path.join(cdir, "session-%s.json" % sid)
        if os.path.exists(flag) or not os.path.exists(snap_path):
            return 0
        with open(snap_path, encoding="utf-8") as f:
            old = json.load(f)
        new = lib.take_snapshot(cfg, project, "stop_reminder")
        code_changed = any(
            (old.get("repos", {}).get(n) or {}) != info for n, info in new["repos"].items()
            if n in old.get("repos", {}))
        worklog_same = old.get("worklog_mtime") == new["worklog_mtime"]
        new_mem = set(new["memories"]) - set(old.get("memories", []))
        db_mode = bool(sr.get("history_db"))
        db_same = old.get("history_db") == new.get("history_db")
        if code_changed and worklog_same and not new_mem and (db_same or not db_mode):
            open(flag, "w", encoding="utf-8").close()
            msg = (lib.t(cfg, "stop_block_db") if db_mode or sr.get("mcp_save") else
                   lib.t(cfg, "stop_block", worklog=sr["worklog"], memories=sr["memories_dir"]))
            print(json.dumps({"decision": "block", "reason": msg}, ensure_ascii=False))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
