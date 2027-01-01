#!/usr/bin/env python3
"""Shared helpers for keel hooks: config, i18n, glob matching, git, snapshot."""
import copy
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import time

DEFAULTS = {
    "lang": "en",
    "repos": ["."],
    "env": {
        "protected_globs": [".env", ".env.*", "*.env"],
        "allowed_globs": [".env.example", ".env.sample", ".env.template",
                          ".env.*.example", ".env.dist"],
        "keys_helper": ".claude/keel/hooks/env-keys.sh",
    },
    "extra_protected_paths": [".claude/settings.local.json"],
    "secret_scan": {"enabled": True, "use_gitleaks": "auto"},
    "session_start": {"enabled": True, "memories_dir": ".claude/memories",
                      "worklog": ".claude/WORKLOG.md", "max_memories": 3, "history_db": ""},
    "stop_reminder": {"enabled": True, "worklog": ".claude/WORKLOG.md",
                      "memories_dir": ".claude/memories", "history_db": ""},
    "ticket_context": {"enabled": True, "prefixes": [], "max_hits": 5,
                       "start_task": ".claude/skills/start-task/SKILL.md",
                       "history_dirs": [".claude/memories", ".claude/plans", ".claude/backlog", ".claude/decisions"],
                       "worklog": ".claude/WORKLOG.md"},
    "history_recall": {"enabled": False, "max_hits": 3},
    "update_notice": {"enabled": True},
}

MESSAGES = {
    "env_blocked": {
        "en": ("BLOCKED: '{target}' is an env/secret file. Claude must not read or modify "
               "its values. To list key names only, run: {helper} <file>"),
        "vi": ("BỊ CHẶN: '{target}' là file env/secret. Claude không được đọc hoặc sửa giá trị "
               "trong file này. Để xem danh sách tên key, chạy: {helper} <file>"),
    },
    "env_search_blocked": {
        "en": ("BLOCKED: this search would print values from '{target}', an env/secret file inside the searched "
               "folder. Leave env files out and run it again: {hint}. A narrower folder also works."),
        "vi": ("BỊ CHẶN: lệnh tìm này sẽ in ra giá trị trong '{target}', file env/secret nằm trong thư mục được "
               "tìm. Hãy loại các file env ra rồi chạy lại: {hint}. Hoặc tìm trong thư mục hẹp hơn."),
    },
    "bad_json": {
        "en": "BLOCKED: hook could not parse its JSON input (fail closed).",
        "vi": "BỊ CHẶN: hook không parse được JSON input (fail closed).",
    },
    "scan_failed": {
        "en": "secret scan failed: {reason}; ask the user to verify manually",
        "vi": "secret scan failed: {reason}; hãy nhờ user kiểm tra thủ công",
    },
    "scan_slow": {
        "en": "it took too long; the user can run the git command in their own terminal",
        "vi": "quét quá lâu; user có thể tự chạy lệnh git này trong terminal của họ",
    },
    "scan_found": {
        "en": ("BLOCKED: possible secrets detected in the changes to be {action}:\n{items}\n"
               "Stop now, warn the user about these findings, and do NOT bypass this check "
               "(no --no-verify, no rewriting the command). Remove the secrets and use "
               "environment variables instead."),
        "vi": ("BỊ CHẶN: phát hiện secret có thể bị lộ trong thay đổi sắp {action}:\n{items}\n"
               "Dừng lại ngay, cảnh báo user về các finding này, và KHÔNG bypass check này "
               "(không dùng --no-verify, không viết lại command). Hãy xóa secret và dùng "
               "environment variable."),
    },
    "scan_in_history": {
        "en": ("The commits named above still contain it: removing it in a new commit is not enough, a push sends every commit. Ask the "
               "user before rewriting these unpushed commits. If the secret was ever shared, it has to be replaced (rotated)."),
        "vi": ("Các commit nêu trên vẫn chứa nó: xoá trong một commit mới là chưa đủ, vì push gửi đi mọi commit. Hãy hỏi user trước khi "
               "viết lại các commit chưa push này. Nếu secret đã từng lộ ra ngoài thì phải đổi secret mới."),
    },
    "scan_allow": {
        "en": ("Only the user can decide that a finding is a false alarm: they add its id, shown in [ ], to secret_scan.allow in "
               ".claude/keel/hooks/keel-hooks.json."),
        "vi": ("Chỉ user mới được quyết định một finding là báo nhầm: khi đó user thêm mã trong [ ] vào secret_scan.allow của "
               ".claude/keel/hooks/keel-hooks.json."),
    },
    "scan_do_commit": {"en": "committed", "vi": "commit"},
    "scan_do_push": {"en": "pushed", "vi": "push"},
    "scan_env_file": {
        "en": "env file in commit/push: {path}",
        "vi": "env file nằm trong commit/push: {path}",
    },
    "scan_secret_file": {
        "en": "file that holds secrets in commit/push: {path}",
        "vi": "file chứa secret nằm trong commit/push: {path}",
    },
    "scan_env_value": {"en": "the value of {name} in {file}", "vi": "giá trị của {name} trong {file}"},
    "scan_message": {"en": "commit message", "vi": "commit message"},
    "scan_command": {"en": "this command", "vi": "lệnh này"},
    "ss_date": {"en": "Today: {d}", "vi": "Hôm nay: {d}"},
    "ss_repo": {
        "en": "Repo {name}: branch {branch}, {n} changed file(s){ab}",
        "vi": "Repo {name}: branch {branch}, {n} file thay đổi{ab}",
    },
    "ss_old_hook": {
        "en": ("Repo {name}: its git pre-commit hook looks for the secret scanner in an old folder and lets every commit "
               "through. Tell the user, and offer: cp .claude/keel/hooks/git-pre-commit.sh \"{hook}\""),
        "vi": ("Repo {name}: hook pre-commit của git tìm trình quét secret ở thư mục cũ nên cho mọi commit đi qua. "
               "Báo cho user và đề nghị chạy: cp .claude/keel/hooks/git-pre-commit.sh \"{hook}\""),
    },
    "ss_memories": {"en": "Recent memories:", "vi": "Memory gần đây:"},
    "ss_team": {"en": "The history has not reached the team for {h} hours; {n} entries wait here. Tell the user. Details: {cmd} status",
                "vi": "Lịch sử chưa gửi được cho team trong {h} giờ; {n} entry đang chờ ở máy này. Hãy báo người dùng. Chi tiết: {cmd} status"},
    "ss_backlog": {"en": "Backlog, not done yet ({n}): {items}. All: memory_search with kind=backlog.",
                   "vi": "Backlog, chưa làm ({n}): {items}. Xem hết: memory_search với kind=backlog."},
    "ss_worklog": {"en": "Last worklog entry: {h}", "vi": "Entry worklog cuối: {h}"},
    "stop_block": {
        "en": ("Code changed during this session, but neither WORKLOG.md nor a memory file "
               "was updated. Append an entry to {worklog} in the format "
               "`## YYYY-MM-DD HH:mm, <ticket>, <summary>` and write a memory file "
               "`{memories}/YYYY-MM-DD_HHmm-<slug>.md` following the template, or briefly "
               "tell the user why you are not doing so."),
        "vi": ("Code đã thay đổi trong session này nhưng chưa cập nhật WORKLOG.md và chưa có "
               "memory file mới. Hãy thêm entry vào {worklog} theo format "
               "`## YYYY-MM-DD HH:mm, <ticket>, <summary>` và tạo memory file "
               "`{memories}/YYYY-MM-DD_HHmm-<slug>.md` theo template, hoặc nói ngắn gọn với "
               "user lý do không làm."),
    },
    "stop_block_db": {
        "en": ("Code changed during this session, but nothing was saved to the project history. Save a worklog "
               "entry and a memory with the keel-memory tool memory_save (kind \"worklog\" and \"memory\", body "
               "following .claude/keel/templates/memory.md), or briefly tell the user why you are not doing so."),
        "vi": ("Code đã thay đổi trong session này nhưng chưa lưu gì vào lịch sử dự án. Hãy lưu một entry worklog "
               "và một memory bằng tool memory_save của keel-memory (kind \"worklog\" và \"memory\", body theo "
               ".claude/keel/templates/memory.md), hoặc nói ngắn gọn với user lý do không làm."),
    },
    "up_keel": {
        "en": "\033[1mkeel {new}\033[0m is out, you have {old}{title}\n    → run \033[1;36m/keel:update\033[0m",
        "vi": "Đã có \033[1mkeel {new}\033[0m, bạn đang dùng {old}{title}\n    → chạy \033[1;36m/keel:update\033[0m",
    },
    "up_setup": {
        "en": "This project was set up with keel {old}, you now have {new}\n    → run \033[1;36m/keel:setup\033[0m to bring its files up to date",
        "vi": "Dự án này được setup bằng keel {old}, máy bạn đã có {new}\n    → chạy \033[1;36m/keel:setup\033[0m để cập nhật file của dự án",
    },
    "up_behind": {
        "en": "This project was set up with keel {new}, yours is older ({old})\n    → run \033[1;36m/keel:update\033[0m",
        "vi": "Dự án này được setup bằng keel {new}, bản của bạn cũ hơn ({old})\n    → chạy \033[1;36m/keel:update\033[0m",
    },
    "up_graphify": {
        "en": "graphify {old} is older than the version keel is tested with ({new})\n    → run \033[1;36m/keel:update\033[0m",
        "vi": "graphify {old} cũ hơn bản mà keel đã kiểm thử ({new})\n    → chạy \033[1;36m/keel:update\033[0m",
    },
    "tc_head": {"en": "[keel] Ticket in this prompt: {tickets}", "vi": "[keel] Prompt có ticket: {tickets}"},
    "tc_hits": {"en": "Related project history (keel-memory, read with memory_get <id> if relevant):",
                "vi": "Lịch sử liên quan của dự án (keel-memory, đọc chi tiết bằng memory_get <id> nếu cần):"},
    "hr_hits": {"en": "[keel] Project history that may be about the same topic (found automatically; read with the keel-memory "
                      "tool memory_get <id> if it helps, otherwise ignore it):",
                "vi": "[keel] Lịch sử dự án có thể cùng chủ đề (tự tìm; đọc bằng tool memory_get <id> của keel-memory nếu có ích, "
                      "không thì bỏ qua):"},
    "tc_none": {"en": "No project history mentions it yet.", "vi": "Chưa có lịch sử nào của dự án nhắc tới ticket này."},
    "tc_guide": {
        "en": ("If the user wants to work on this ticket (not just ask about it): read the ticket through the ticket MCP "
               "server if available, check the history above, then follow {skill} (explore read-only, plan in plan mode, "
               "branch only after the plan is approved). If they only ask about it, just answer."),
        "vi": ("Nếu user muốn làm ticket này (không chỉ hỏi thông tin): đọc ticket qua MCP ticket nếu có, xem lịch sử ở trên, "
               "rồi làm theo {skill} (khám phá chỉ đọc, lập plan trong plan mode, chỉ tạo branch sau khi plan được duyệt). "
               "Nếu user chỉ hỏi thì chỉ trả lời."),
    },
}


def utf8_streams():
    """Input and output in UTF-8 with plain line ends; Windows would use an old code page."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors=s.errors, newline=None if s is sys.stdin else "\n")


utf8_streams()  # every hook imports this module first


def deep_merge(base, over):
    out = copy.deepcopy(base)
    if not isinstance(over, dict):
        return out
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def project_dir():
    d = os.environ.get("CLAUDE_PROJECT_DIR")
    return os.path.abspath(d) if d else os.getcwd()


def load_config(project=None):
    project = project or project_dir()
    path = os.path.join(project, ".claude", "keel", "hooks", "keel-hooks.json")
    try:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, ValueError):
        user = {}
    cfg = deep_merge(DEFAULTS, user)
    if cfg.get("lang") not in ("vi", "en"):
        cfg["lang"] = "en"
    return cfg


def t(cfg, key, **kw):
    return MESSAGES[key][cfg.get("lang", "en")].format(**kw)


def slashes(path):
    return path.replace(os.sep, "/")


def rel_to_project(path, project, cwd=None):
    """Normalized path relative to project dir (or normalized abs path if outside)."""
    if not os.path.isabs(path):
        path = os.path.join(cwd or project, path)
    path = os.path.normpath(path)
    try:
        rel = os.path.relpath(path, project)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


def match_glob(path, globs):
    """True if basename or the normalized relative path matches any glob. macOS and Windows open `.env` for `.ENV` too."""
    norm, globs = path.replace("\\", "/").lower(), [g.lower() for g in globs]
    base = norm.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(base, g) or fnmatch.fnmatchcase(norm, g) for g in globs)


def is_env_file(path, cfg):
    env = cfg["env"]
    return match_glob(path, env["protected_globs"]) and not match_glob(path, env["allowed_globs"])


def cache_dir(project=None):
    d = os.path.join(project or project_dir(), ".claude", ".cache", "keel")
    os.makedirs(d, exist_ok=True)
    return d


def safe_sid(sid):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid or "unknown"))


def git(repo, *args, timeout=30, env=None):
    """Run git in repo; returns (returncode, stdout_text). rc=-1 if git unusable. `env` is added to the environment."""
    try:
        p = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=timeout,
                           env=dict(os.environ, **env) if env else None)
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return p.returncode, p.stdout.decode("utf-8", "replace")


def is_git_repo(repo):
    return os.path.isdir(repo) and git(repo, "rev-parse", "--git-dir")[0] == 0


def repo_paths(cfg, project):
    return [(r, os.path.normpath(os.path.join(project, r))) for r in cfg.get("repos", ["."])]


# keep our own snapshot/flag files out of change detection
CACHE_EXCLUDE = ("--", ".", ":(exclude).claude/.cache")


def repo_state(repo):
    """(head_sha, state_hash) of a git repo; (None, None) if not a repo."""
    if not is_git_repo(repo):
        return None, None
    rc, head = git(repo, "rev-parse", "HEAD")
    head = head.strip() if rc == 0 else ""
    _, status = git(repo, "status", "--porcelain", *CACHE_EXCLUDE)
    _, numstat = git(repo, "diff", "HEAD", "--no-color", *CACHE_EXCLUDE)
    h = hashlib.sha1((status + "\0" + numstat).encode("utf-8", "replace")).hexdigest()
    return head, h


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def _memfiles(d):
    try:
        return sorted(n for n in os.listdir(d) if n.endswith(".md"))
    except OSError:
        return []


def _ro_uri(path):
    from pathlib import Path
    return Path(os.path.abspath(path)).as_uri() + "?mode=ro"


def drop_forwarders(project, age=86400):
    """Remove the scripts keel left under the old names of its hooks (.claude/hooks/) for sessions that were open during the move."""
    d = os.path.join(project, ".claude", "hooks")
    try:
        for name in os.listdir(d) if os.path.isdir(d) else []:
            p = os.path.join(d, name)
            if not name.endswith(".py") or os.path.islink(p) or not os.path.isfile(p) or time.time() - os.path.getmtime(p) <= age:
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                ours = "keel: forwards to .claude/keel/hooks" in f.read(300)
            if ours:
                os.unlink(p)
                if not os.listdir(d):
                    os.rmdir(d)
    except OSError:
        pass


def open_index(project):
    """The project's history index, or None when keel-memory is not installed."""
    memdb = os.path.join(project, ".claude", "keel", "memdb")
    if not os.path.isfile(os.path.join(memdb, "keel_memdb.py")):
        return None
    sys.path.insert(0, memdb)
    import keel_memdb  # noqa
    return keel_memdb.Index(project)


def db_stamp(path):
    """(entries, last change) of the history database, or None when there is none. Backlog items do not count: they say
    what is still to do, not what was done."""
    if not path or not os.path.isfile(path):
        return None
    try:
        import sqlite3
        c = sqlite3.connect(_ro_uri(path), uri=True, timeout=2)
        try:
            row = c.execute("SELECT count(*), max(updated_at) FROM entries WHERE kind != 'backlog'").fetchone()
        finally:
            c.close()
        return [row[0], row[1]] if row[0] else None
    except Exception:
        return None


def db_recent(path, n):
    """Recent memories [(id, date, title)] and the last worklog title from the history database."""
    if not path or not os.path.isfile(path):
        return [], None
    try:
        import sqlite3
        c = sqlite3.connect(_ro_uri(path), uri=True, timeout=2)
        try:
            mems = [tuple(r) for r in c.execute(
                "SELECT id, date, title FROM entries WHERE kind='memory' ORDER BY created_at DESC LIMIT ?", (n,))]
            wl = c.execute("SELECT title FROM entries WHERE kind='worklog' ORDER BY created_at DESC LIMIT 1").fetchone()
        finally:
            c.close()
        return mems, (wl[0] if wl else None)
    except Exception:
        return [], None


def take_snapshot(cfg, project, section):
    s = cfg[section]
    repos = {}
    for name, path in repo_paths(cfg, project):
        head, h = repo_state(path)
        repos[name] = {"head": head, "status_hash": h}
    return {
        "repos": repos,
        "worklog_mtime": _mtime(os.path.join(project, s["worklog"])),
        "memories": _memfiles(os.path.join(project, s["memories_dir"])),
        "history_db": db_stamp(os.path.join(project, s["history_db"])) if s.get("history_db") else None,
        "timestamp": time.time(),
    }
