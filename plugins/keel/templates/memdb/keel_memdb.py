#!/usr/bin/env python3
"""keel-memory: SQLite (FTS5) search index over the project's work history, served as a local MCP server (stdio).

Two storage modes (chosen at setup):
  files  - .claude/memories, plans, backlog, decisions and .claude/WORKLOG.md (one entry per "## " heading)
           are the source of truth; memory_save / `save` writes such a file, and files written by hand count as well.
  db     - entries are saved with memory_save / `save` into .claude/data/history.db (the store, gitignored, never
           rebuilt); `export` writes them back out as markdown. Files that exist are still indexed.
A backlog entry is work for later. `update --done` turns that same entry into a memory: what was done, then the original text.
Either way the search index lives in .claude/.cache/keel/memory.db (gitignored, rebuildable) and is refreshed
incrementally on every call.

Usage:
  keel_memdb.py serve                     MCP server on stdin/stdout (used by .mcp.json)
  keel_memdb.py index [--rebuild]         refresh the index
  keel_memdb.py search <words> [--kind K] [--ticket T] [--since YYYY-MM-DD] [--limit N]
  keel_memdb.py get <id>
  keel_memdb.py stats
  keel_memdb.py save --kind memory|plan|worklog|backlog --title T [--tickets "A-1 #2"] [--keywords "a, b"] [--date "YYYY-MM-DD HH:mm"] < body
  keel_memdb.py update <id> [--title T] [--append | --done] [--tickets "A-1"] [--keywords "a, b"] < body
  keel_memdb.py ui [words] [--no-open]    browse and filter everything in the browser (127.0.0.1 only, read-only)
  keel_memdb.py ui --static FILE.html     the same page as one self-contained file with the data inside
  keel_memdb.py export [--out DIR]        write db entries as markdown (default .claude/export/<timestamp>/)
Python 3.8+ stdlib only. Secrets that look like tokens/keys are redacted before indexing.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

VERSION = "1.8.0"
# FTS5 strips accents but "đ" is its own letter, so "diem" would never find "điểm": fold it ourselves
FOLD = str.maketrans("đĐ", "dD")
# words that say nothing about the topic; compared with their accents, so "đang" is dropped but "đăng" (nhập) is kept
STOP = set("""
the and for with that this from are was were you your our can could should would will have has had not but all any
how what why when where which who does did done let get got use used using make made need want please help add fix
update change check run see look into out now new old also just like then than them they its there here some more
about after before again file files code project task work bug error issue
và của là có không cho với này đó kia thì mà được bị các những một hai ba khi nào sao gì như thế nếu nên hãy đã đang sẽ
cần muốn giúp tôi mình bạn em anh chị ơi nhé nha đi rồi vẫn còn cũng lại ra vào lên xuống trong ngoài trên dưới sau trước
từ đến để do vì bằng theo về hơn nữa thêm sửa xoá xóa làm viết tạo chạy xem kiểm tra lỗi phần việc cái chỗ file dự án
hoặc hay chỉ rất quá lần bây giờ hiện tại tiếp tục
""".split())
# folders in .claude/ and files such as WORKLOG.md, in the spellings people use
SOURCES = {"memories": "memory", "memory": "memory", "plans": "plan", "plan": "plan", "decisions": "decision", "adr": "decision",
           "adrs": "decision", "worklog": "worklog", "worklogs": "worklog", "backlog": "backlog", "backlogs": "backlog"}
TEXT = {".md", ".markdown", ".txt"}
KINDS = ["memory", "plan", "decision", "worklog", "backlog"]
SAVE_KINDS = ["memory", "plan", "worklog", "backlog"]  # decisions (ADRs) stay files: they are reviewed like code
STORE_REL = ".claude/data/history.db"
MAX_SAVE = 200_000
MAX_IMPORT = 2_000_000  # existing files may be longer than what an agent is allowed to save
PAGE = 20_000  # characters memory_get returns per call
MAX_BODY = 20_000_000  # WORKLOG grows forever; entries are split, so size is fine
DATE_RE = re.compile(r"(20\d\d)[-_./]?(0[1-9]|1[0-2])[-_./]?(0[1-9]|[12]\d|3[01])")
DMY_RE = re.compile(r"(?<!\d)(0?[1-9]|[12]\d|3[01])[/.-](0?[1-9]|1[0-2])[/.-](20\d\d)(?!\d)")  # 29/12/2026, day first
TICKET_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")
NUMBER_RE = re.compile(r"(?<![\w&#!])[#!]\d{1,7}\b")  # GitHub/GitLab #123, !45: only where a ticket is expected
TICKET_LINE = re.compile(r"(?im)^[\s*_-]*tickets?[\s*_]*:(.*)$")
KEYWORDS_LINE = re.compile(r"(?im)^[ \t*_-]*(?:keywords|tags|từ kho[áa]|từ khóa)[ \t*_]*:[ \t*_]*(.+)$")
STATUS_LINE = re.compile(r"(?im)^[ \t*_>-]*(?:status|trạng thái|tình trạng)[ \t*_]*:")
DONE_LINE = re.compile(r"(?im)^[ \t*_>-]*(?:status|trạng thái|tình trạng)[ \t*_]*:[ \t*_]*(?:done|closed|completed|finished|shipped|xong|đã xong|hoàn thành|đã hoàn thành)\b")
PRIORITY_LINE = re.compile(r"(?im)^[ \t*_>-]*(?:priority|(?:độ |mức )?ưu tiên)[ \t*_]*:[ \t*_]*(?:(high|urgent|critical|p0|p1|cao|gấp|khẩn)|(low|p3|p4|thấp))\b")
SECRET_RES = [re.compile(p) for p in (
    r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
    r"gh[pousr]_[A-Za-z0-9]{36,}", r"github_pat_[A-Za-z0-9_]{22,}", r"glpat-[A-Za-z0-9_-]{20,}",
    r"xox[baprs]-[A-Za-z0-9-]{10,}", r"AIza[0-9A-Za-z_-]{35}", r"sk_live_[0-9a-zA-Z]{24,}",
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)\b\s*[:=]\s*['\"]?[^\s'\"]{6,}")]


def project_root():
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env and Path(env, ".claude").is_dir():
        return Path(env)
    return Path(__file__).resolve().parents[3]  # <root>/.claude/keel/memdb/keel_memdb.py


def content_sha(raw):
    """The same for a file git checked out with CRLF on Windows."""
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def redact(text):
    for r in SECRET_RES:
        text = r.sub("[REDACTED]", text)
    return text


def file_kind(kind, text):
    """A finished item in a backlog folder is history, not work to do."""
    return "memory" if kind == "backlog" and DONE_LINE.search(text) else kind


def folder_note(path, kind):
    """backlog/README.md explains the folder: it is neither work to do nor history."""
    path = Path(path)
    return kind == "backlog" and path.stem.lower() in ("readme", "index") and path.parent.name.lower() in ("backlog", "backlogs")


def priority(body):
    m = PRIORITY_LINE.search(unicodedata.normalize("NFC", body or ""))
    return "medium" if not m else "high" if m.group(1) else "low"


def kind_label(kind, body):
    """How an entry is announced: work that is still to do must never read like work that was done."""
    return f"backlog, not done yet · {priority(body)}" if kind == "backlog" else kind


def finished(new, old, title, date):
    """Text of the memory a backlog entry becomes: the result, then the request as it was, below one heading.
    Also returns the old keywords, so that the memory keeps a single Keywords line."""
    words = [w for line in KEYWORDS_LINE.findall(old) for w in re.split(r"[,;]", line)]
    old = KEYWORDS_LINE.sub("", old).strip()
    first = re.match(r"# (.*)\n?", old)
    if first and first.group(1).strip() == title:
        old = old[first.end():].strip()
    parts = re.split(r"(?ms)(^[ \t]*```.*?^[ \t]*```[ \t]*$)", old)  # a "# comment" in a code block is not a heading
    old = "".join(p if n % 2 else re.sub(r"(?m)^#{1,2} ", "### ", p) for n, p in enumerate(parts))
    return new.strip() + f"\n\n## Backlog ({date or '?'})" + (f"\n\n{old}" if old else ""), words


def find_date(*texts):
    for t in texts:
        m = DATE_RE.search(t or "")
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        m = DMY_RE.search(t or "")
        if m:
            return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return None


def ticket_ids(*fields, text=""):
    """Ids in fields meant for tickets (LMS-41, #123, !45, any case) and LMS-41 style ids anywhere in the text."""
    found = []
    for f in [*fields, *TICKET_LINE.findall(text)]:
        found += TICKET_RE.findall(str(f or "").upper()) + NUMBER_RE.findall(str(f or ""))
    return list(dict.fromkeys(found + TICKET_RE.findall(text)))


def _word_list(keywords):
    return list(keywords) if isinstance(keywords, (list, tuple)) else re.split(r"[,;\n]", str(keywords or ""))


def add_keywords(body, keywords):
    """One `Keywords:` line in the text itself, so that files, exports and the index all have it."""
    keywords = [k for k in _word_list(keywords) if str(k).strip()]
    m = KEYWORDS_LINE.search(body)
    words = (re.split(r"[,;]", m.group(1)) if m else []) + [re.sub(r"\s+", " ", str(k)) for k in keywords]
    words = list({plain(w.strip()): w.strip() for w in reversed(words) if w.strip()}.values())[::-1]
    if not keywords or not words:
        return body
    line = "Keywords: " + redact(", ".join(w[:80] for w in words[:40]))
    return body[:m.start()] + line + body[m.end():] if m else body.rstrip() + "\n\n" + line


def name_parts(word):
    """QuizTimer -> quiz timer, parseHTML5 -> parse html5; "" for a plain word."""
    parts = re.findall(r"[A-Z]+(?![a-z])\d*|[A-Z]?[a-z]+\d*|\d+", word)
    return " ".join(parts).lower() if len(parts) > 1 else ""


def index_extra(text):
    """What the text means but does not spell out as separate words: its keywords line and the parts of code names."""
    names = dict.fromkeys(name_parts(w) for w in dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", text)))
    return " . ".join([k.translate(FOLD) for k in KEYWORDS_LINE.findall(text)] + [n for n in names if n])


def doc_title(text, fallback):
    """title, then description, then the first heading; `name` is last because it is usually a slug."""
    fm = re.match(r"^---\n(.*?)\n---", text, re.S)

    def field(key):
        m = re.search(r"(?m)^%s:[ \t]*(.*)((?:\n[ \t]+.*)*)" % key, fm.group(1)) if fm else None
        if not m:
            return ""
        first = "" if re.match(r"[|>][+-]?\d*$", m.group(1).strip()) else m.group(1)
        value = " ".join((first + " " + m.group(2)).split()).strip("'\"")
        return value if len(value) <= 100 else value[:100].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"
    body = text[fm.end():] if fm else text
    heading = next((ln.lstrip("# ").strip() for ln in body.splitlines() if ln.startswith("#") and ln.strip("# ")), "")
    return field("title") or field("description") or heading or field("name") or fallback


def split_worklog(text):
    """[(heading, body)] of a worklog in any common shape: entries under "## ", or under the heading level that has dates."""
    dated = {n: sum(1 for h in re.findall(r"(?m)^#{%d} .*" % n, text) if re.search(r"20\d\d[-_./]?\d\d", h) or DMY_RE.search(h))
             for n in (1, 2, 3)}
    level = 2 if dated[2] or not any(dated.values()) else max(dated, key=dated.get)
    parts = re.split(r"(?m)^(?=#{%d} )" % level, text)
    mark = "#" * level + " "
    entries = [(p.splitlines()[0][len(mark):].strip(), "\n".join(p.splitlines()[1:]).strip()) for p in parts if p.startswith(mark)]
    head = "" if not parts or parts[0].startswith(mark) else parts[0]
    return head, entries


LIST_NAME = re.compile(r"^(?:backlogs?|to[-_ ]?dos?|tasks?|ideas?)$", re.I)
DONE_HEAD = re.compile(r"^(?:\[x\]|✅|☑|✔)\ufe0f?\s*|(?:^|\s*[(\[]|\s[-–—:]\s*)(?:done|closed|completed|finished|shipped|xong|đã xong|hoàn thành|đã hoàn thành)[)\]]?\s*$", re.I)


def split_backlog(name, text):
    """(introduction, [(kind, title, body)]) of a file that lists several backlog items under headings, or None when it is one item.

    An item written by memory_save has sections of its own ("## What", "## Done when"), so a file counts as a list only by its
    name (BACKLOG.md, todo.md) or when at least two of its "## " sections have their own priority or status."""
    fences, inside = [], False
    lines = text.splitlines()
    for ln in lines:  # a "# comment" in a code block is not a heading
        mark = bool(re.match(r"[ \t]*(?:```|~~~)", ln))
        fences.append(inside or mark)
        inside = inside != mark
    heads = [(n, len(m.group(1)), m.group(2).strip()) for n, ln in enumerate(lines) if not fences[n]
             for m in [re.match(r"(#{1,3})[ \t]+(.*)", ln)] if m]
    tops, named = [h for h in heads if h[1] == 1], bool(LIST_NAME.match(Path(name).stem))
    if named and len(tops) > 1 and not re.search(r"backlog|to-?do|tasks?|ideas?|việc", tops[0][2], re.I):
        level = 1
    else:
        level = 2 if not named or any(h[1] == 2 for h in heads) else 3
    at = [n for n, lv, _ in heads if lv == level]
    items = []
    for n, end in zip(at, at[1:] + [len(lines)]):
        stop = next((k for k, lv, _ in heads if n < k < end and lv < level), end)  # "# Archive" after the items is not part of the last one
        head, body = re.sub(r"^#+[ \t]+", "", lines[n]).strip(), "\n".join(lines[n + 1:stop]).strip()
        title = re.sub(r"^\[ \]\s*", "", DONE_HEAD.sub("", head)).strip() or head
        items.append(("memory" if DONE_HEAD.search(head) else file_kind("backlog", body), title, body, "\n".join(lines[stop:end])))
    own = sum(1 for _, _, body, _ in items if PRIORITY_LINE.search(body) or DONE_LINE.search(body) or STATUS_LINE.search(body))
    if not items or not named and own < 2:
        return None
    rest = "\n".join(["\n".join(lines[:at[0]])] + [x[3] for x in items if x[3]]).strip()
    return rest, [(k, t, f"# {t}\n\n{b}".strip()) for k, t, b, _ in items]


def intro_text(head):
    """An introduction that says something beyond the title line and keel's own "Each entry: ..." hint, or nothing."""
    keep = [ln for ln in head.splitlines() if ln.strip() and not ln.startswith("# ") and not re.match(r"^(Each entry|Mỗi mục): `## YYYY", ln)]
    return head.strip() if keep else ""


def file_entries(kind, name, text):
    """What one history file becomes in the store: dicts with kind, title, date, body. Nothing of the text is dropped."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    if not text.strip():
        return []
    listed = split_backlog(name, text) if kind == "backlog" else None
    if listed:
        out = [{"kind": k, "title": t, "date": find_date(t, b[:400], name), "body": b} for k, t, b in listed[1]]
        intro = intro_text(listed[0])
        return out + ([{"kind": "memory", "title": doc_title(intro, Path(name).stem), "date": find_date(name), "body": intro}] if intro else [])
    if kind != "worklog":
        kind = file_kind(kind, text)
        return [{"kind": kind, "title": doc_title(text, Path(name).stem), "date": find_date(name, text[:400]), "body": text.strip()}]
    head, entries = split_worklog(text)
    out = [{"kind": "worklog", "title": t or "—", "date": find_date(t) or find_date(name), "body": b} for t, b in entries]
    if intro_text(head):
        out.insert(0, {"kind": "memory" if entries else "worklog", "title": doc_title(head, Path(name).stem),
                       "date": find_date(name, head), "body": head.strip()})
    return out


class Store:
    """The persistent history database used in 'db' mode. Unlike the index it is never rebuilt or deleted."""

    def __init__(self, root, create=False):
        self.path = Path(root) / STORE_REL
        self.c = None
        if create or self.path.is_file():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.c = sqlite3.connect(str(self.path), timeout=10)
            self.c.row_factory = sqlite3.Row
            if create:  # only for writing: a search must leave the database as it is
                self.c.execute("CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,"
                               " title TEXT NOT NULL, date TEXT, tickets TEXT, body TEXT, created_at REAL, updated_at REAL)")
            cols = self.cols = {r[1] for r in self.c.execute("PRAGMA table_info(entries)")}
            if not create:
                if not cols:
                    self.c.close()
                    self.c = None
                return
            for col in ("source", "src_sha"):  # added in 1.3: where an imported entry came from
                if col not in cols:
                    self.c.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")
                    cols.add(col)
            self.c.commit()

    def imported_shas(self):
        return {r[0] for r in self.c.execute("SELECT DISTINCT src_sha FROM entries WHERE src_sha IS NOT NULL")} if self.c and "src_sha" in self.cols else set()

    def import_file(self, kind, source, raw):
        """Import one history file (bytes). All or nothing; entries already stored are not added twice."""
        import time
        entries, added, redacted = file_entries(kind, Path(source).name, raw.decode("utf-8")), 0, False
        sha, now = content_sha(raw), time.time()
        if sha in self.imported_shas():  # imported before; its entries may have been updated since
            return {"entries": len(entries), "added": 0, "redacted": False}
        for e in entries:
            title, body = redact(e["title"]), redact(e["body"])
            redacted = redacted or (title, body) != (e["title"], e["body"])
            if len(body) > MAX_IMPORT:
                raise ValueError(f"entry too long ({len(body)} chars, max {MAX_IMPORT})")
            e.update(title=title, body=body)
        with self.c:  # one transaction per file
            for e in entries:
                same = self.c.execute("SELECT id FROM entries WHERE kind=? AND title=? AND body=?",
                                      (e["kind"], e["title"], e["body"])).fetchone()
                if same:
                    self.c.execute("UPDATE entries SET src_sha=?, source=coalesce(source, ?) WHERE id=?", (sha, source, same[0]))
                    continue
                tickets = " ".join(ticket_ids(e["title"], text=f"{e['title']}\n{e['body']}"))
                self.c.execute("INSERT INTO entries(kind,title,date,tickets,body,created_at,updated_at,source,src_sha)"
                               " VALUES(?,?,?,?,?,?,?,?,?)",
                               (e["kind"], e["title"], e["date"], tickets, e["body"], now, now, source, sha))
                added += 1
            for e in entries:  # read back before anyone deletes the file
                if not self.c.execute("SELECT 1 FROM entries WHERE kind=? AND title=? AND body=?",
                                      (e["kind"], e["title"], e["body"])).fetchone():
                    raise ValueError("import verification failed")
        return {"entries": len(entries), "added": added, "redacted": redacted}

    def rows(self):
        return list(self.c.execute("SELECT * FROM entries ORDER BY id")) if self.c else []

    def row(self, entry_id):
        return self.c.execute("SELECT * FROM entries WHERE id=?", (int(entry_id),)).fetchone() if self.c else None

    @staticmethod
    def _stamp(date):
        import datetime as dt
        now = dt.datetime.now()
        if date and re.match(r"^\d{4}-\d\d-\d\d( \d\d:\d\d)?$", date.strip()):
            return date.strip() if " " in date.strip() else date.strip() + now.strftime(" %H:%M")
        return now.strftime("%Y-%m-%d %H:%M")

    def save(self, kind, title, body, tickets="", date=None, keywords=None):
        import time
        if kind not in SAVE_KINDS:
            raise ValueError(f"kind must be one of {SAVE_KINDS} (decisions/ADRs stay files)")
        title, body = redact((title or "").strip()), add_keywords(redact(body or ""), keywords)
        if not title:
            raise ValueError("title is required")
        if len(body) > MAX_SAVE:
            raise ValueError(f"body too long ({len(body)} chars, max {MAX_SAVE})")
        tickets = " ".join(ticket_ids(tickets, title, text=body[:2000]))
        stamp = self._stamp(date)
        if kind == "worklog":  # same shape as a WORKLOG.md heading
            title = f"{stamp}, {tickets.split()[0] if tickets else '—'}, {title}"
        now = time.time()
        cur = self.c.execute("INSERT INTO entries(kind,title,date,tickets,body,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                             (kind, title, stamp[:10], tickets, body, now, now))
        self.c.commit()
        return cur.lastrowid

    def done(self, entry_id, body, title=None, tickets="", keywords=None):
        """A backlog entry becomes a memory, dated today and with the same id."""
        import time
        r = self.row(entry_id)
        if not r or r["kind"] != "backlog":
            raise ValueError(f"db:{entry_id} is not a backlog entry" if r else f"no stored entry {entry_id}")
        title = redact((title or "").strip()) or r["title"]
        text, words = finished(redact(body), r["body"] or "", r["title"], r["date"])
        text = add_keywords(text, words + _word_list(keywords))
        if len(text) > MAX_SAVE:
            raise ValueError("body too long")
        found, now = " ".join(ticket_ids(r["tickets"], tickets, title, text=text[:2000])), time.time()
        with self.c:  # the kind is checked again: two sessions may finish the same item
            if not self.c.execute("UPDATE entries SET kind='memory', title=?, body=?, date=?, tickets=?, created_at=?, updated_at=?"
                                  " WHERE id=? AND kind='backlog'",
                                  (title, text, self._stamp(None)[:10], found, now, now, int(entry_id))).rowcount:
                raise ValueError(f"db:{entry_id} is not a backlog entry any more")

    def update(self, entry_id, body=None, title=None, append=False, keywords=None, tickets=""):
        import time
        r = self.row(entry_id)
        if not r:
            raise ValueError(f"no stored entry {entry_id}")
        new_body = r["body"] or ""
        if body is not None:
            new_body = (new_body.rstrip() + "\n\n" + redact(body)) if append else redact(body)
        new_body = add_keywords(new_body, keywords)
        if len(new_body) > MAX_SAVE:
            raise ValueError("body too long")
        self.c.execute("UPDATE entries SET body=?, title=?, tickets=?, updated_at=? WHERE id=?",
                       (new_body, redact(title.strip()) if title else r["title"],
                        " ".join(ticket_ids(r["tickets"], tickets)) if tickets else r["tickets"], time.time(), int(entry_id)))
        self.c.commit()

    def export(self, root, out=None):
        import datetime as dt
        root = Path(root)
        out = Path(out) if out else root / ".claude" / "export" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        written, worklog = [], []

        def shown_path(p):
            try:
                return p.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:  # --out outside the project
                return str(p)
        rows = self.rows()
        sources = [r["source"] for r in rows if "source" in self.cols]
        for r in rows:
            if r["kind"] == "worklog":
                worklog.append(f"## {r['title']}\n{(r['body'] or '').strip()}\n")
                continue
            slug = re.sub(r"[^a-z0-9]+", "-", r["title"].lower().translate(FOLD)).strip("-")[:48] or f"entry-{r['id']}"
            sub = {"memory": "memories", "plan": "plans", "backlog": "backlog"}.get(r["kind"], r["kind"] + "s")
            f = out / sub / f"{(r['date'] or 'undated')}_{r['id']:04d}-{slug}.md"
            if sources and r["source"] and sources.count(r["source"]) == 1 and not (out / sub / Path(r["source"]).name).exists():
                f = out / sub / Path(r["source"]).name  # imported from a file: give it its own name back
            f.parent.mkdir(parents=True, exist_ok=True)
            text = r["body"] or ""
            f.write_text(text if text.lstrip().startswith(("#", "---")) else f"# {r['title']}\n\n{text}", encoding="utf-8")
            written.append(shown_path(f))
        if worklog:
            out.mkdir(parents=True, exist_ok=True)
            (out / "WORKLOG.md").write_text("# Worklog\n\n" + "\n".join(worklog), encoding="utf-8")
            written.append(shown_path(out / "WORKLOG.md"))
        return {"out": shown_path(out), "files": written}


def plain(text):
    """Lower case without accents, the way the index compares words."""
    t = unicodedata.normalize("NFD", text.lower().translate(FOLD))
    return "".join(c for c in t if not unicodedata.combining(c))


def topic_words(text, cap=40):
    """The words of a prompt worth searching for, without accents, in order."""
    text = re.sub(r"```.*?```|https?://\S+", " ", text, flags=re.S)
    words = (w for w in re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).lower())
             if w not in STOP and len(w) > 2 and not w.isdigit())
    return list(dict.fromkeys(plain(w) for w in words))[:cap]


def query_terms(query, cap=24):
    """The words of a search: [{word, at, exact: [forms], prefix}]. Question words are left out unless nothing else is there."""
    query, terms, at = unicodedata.normalize("NFC", query or ""), {}, 0
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9]{1,9}-\d+\b|[^\W_]+", query)
    topical = [w for w in tokens if w.lower() not in STOP and (len(w) > 1 or w.isdigit())]
    for w in tokens:
        at += 1
        if topical and w not in topical:
            continue
        flat = plain(w).replace("-", " ")
        parts, stem = name_parts(w), ""
        if w.isascii() and w.isalpha() and len(w) >= 4:  # other forms of an English word; Vietnamese words have none
            stem = re.sub(r"(?:(?<=[^s])s|es|ed|ing|ied|ies)$", "", flat)
            stem = stem if len(stem) >= 4 else flat
        terms.setdefault(flat, {"word": w, "at": at, "exact": [flat] + ([parts] if parts else []), "prefix": stem})
    return list(terms.values())[:cap]


def recency(date):
    """1.0 to 1.15: between two equal matches the newer one is more often the one that still holds."""
    import datetime as dt
    try:
        days = (dt.date.today() - dt.date(*map(int, date.split("-")))).days
    except (AttributeError, TypeError, ValueError):
        return 1.0
    return 1 + 0.15 * 0.5 ** (max(0, days) / 180)


def snippet(body, terms, size=240):
    """The part of the text where most of the words are, with «» around them; the start when there are none."""
    forms = [x for t in terms for x in t["exact"] + ([t["prefix"]] if t["prefix"] else [])]
    lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not re.match(r"^(---|\w+:$|#+$)", ln.strip())]
    if not forms:
        return re.sub(r"\s+", " ", " ".join(lines))[:size]
    hits = [sum(1 for t in terms if any(x in p for x in t["exact"] + ([t["prefix"]] if t["prefix"] else [])))
            for p in (plain(ln) + " " + name_parts(ln) for ln in lines)]
    if not any(hits):
        return re.sub(r"\s+", " ", " ".join(lines))[:size]
    n = max(range(len(lines)), key=lambda i: (hits[i], -i) if i or not lines[0].startswith("#") else (hits[i] - 0.5, 0))
    text = re.sub(r"\s+", " ", " ".join(lines[n:n + 4]))
    marks = [m for m in re.finditer(r"[^\W_]+", text) if any(plain(m.group()) == x or t["prefix"] and plain(m.group()).startswith(t["prefix"])
                                                             for t in terms for x in t["exact"])]
    start = max(0, marks[0].start() - 80) if marks and marks[0].start() > size - 60 else 0
    out, pos = [], start
    for m in marks:
        if m.start() >= start and m.end() <= start + size:
            out += [text[pos:m.start()], "«", m.group(), "»"]
            pos = m.end()
    return ("…" if start else "") + "".join(out) + text[pos:start + size] + ("…" if len(text) > start + size else "")


class FileStore:
    """memory_save / memory_update in 'files' mode. Writes markdown in the history folders and nowhere else: saving never
    replaces a file, and updating one first copies it to .claude/.backup/history/."""
    DIRS = {"memory": "memories", "plan": "plans", "backlog": "backlog"}

    def __init__(self, root):
        self.root, self.claude = Path(root), Path(root) / ".claude"

    def save(self, kind, title, body, tickets="", date=None, keywords=None):
        if kind not in SAVE_KINDS:
            raise ValueError(f"kind must be one of {SAVE_KINDS} (write decisions/ADRs as files)")
        title, body = re.sub(r"\s+", " ", redact(title or "")).strip(" #"), add_keywords(redact(body or "").strip(), keywords).strip()
        if not title:
            raise ValueError("title is required")
        if len(body) > MAX_SAVE:
            raise ValueError(f"body too long ({len(body)} chars, max {MAX_SAVE})")
        found = ticket_ids(tickets, title)
        stamp = Store._stamp(date)
        if kind == "worklog":
            f = self.claude / "WORKLOG.md"
            old = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""
            head = f"## {stamp}, {found[0] if found else '—'}, {title}"
            body = re.sub(r"(?m)^#{1,2} ", "### ", body)  # a "## " line would start another entry
            more = "" if set(found[1:]) <= set(ticket_ids(text=body)) else "Tickets: " + " ".join(found) + "\n"
            with open(f, "a", encoding="utf-8") as out:
                out.write(("" if old else "# Worklog\n") + ("\n" if not old or old.endswith("\n") else "\n\n")
                          + head + "\n" + more + (body + "\n" if body else ""))
            return ".claude/WORKLOG.md"
        if not re.match(r"(---\n|# )", body):
            body = f"# {title}\n\n{body}"
        if found and not set(found) <= set(ticket_ids(text=body)):
            body += "\n\nTicket: " + " ".join(found)
        d = self.claude / self.DIRS[kind]
        d.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", plain(title)).strip("-")[:60].strip("-") or kind
        base, n = f"{stamp[:10]}_{stamp[11:].replace(':', '')}-{slug}", 1
        while True:
            f = d / (base + (f"-{n}" if n > 1 else "") + ".md")
            try:
                with open(f, "x", encoding="utf-8") as out:
                    out.write(body + "\n")
                return f.relative_to(self.root).as_posix()
            except FileExistsError:
                n += 1

    def _entry(self, rel, kinds):
        f = (self.root / rel).resolve()
        if f.suffix != ".md" or f.parent not in [(self.claude / self.DIRS[k]).resolve() for k in kinds]:
            raise ValueError("only memories, plans and backlog entries can be updated; for the worklog, save a new entry"
                             if len(kinds) > 1 else f"{rel} is not a backlog entry")
        if not f.is_file():
            raise ValueError(f"no entry {rel}")
        listed = split_backlog(f.name, f.read_text(encoding="utf-8", errors="replace")) if f.parent.name.lower() == "backlog" else None
        if listed:
            raise ValueError(f"{rel} is a list of {len(listed[1])} items; edit the file itself. To finish one: save what was done with "
                             "memory_save (kind memory), then remove its section from the list")
        return f

    def _backup(self, f):
        import shutil
        import time
        bak = self.claude / ".backup" / "history"
        bak.mkdir(parents=True, exist_ok=True)
        stamp, n = time.strftime("%Y%m%d-%H%M%S"), 0
        while True:  # two changes in one moment must not share a name: the second would replace the first
            new = bak / f"{stamp}-{n:03d}-{f.name}"
            try:
                open(new, "xb").close()
                break
            except FileExistsError:
                n += 1
        shutil.copy2(f, new)

    def done(self, rel, body, title=None, tickets="", keywords=None):
        """A backlog file becomes a memory file; returns the new path."""
        f = self._entry(rel, ["backlog"])
        old = f.read_text(encoding="utf-8")
        was = doc_title(old, f.stem)
        text, words = finished(re.sub(r"\A\s*# .*\n?", "", body), old, was, find_date(f.name, old[:400]))
        self._backup(f)
        new = self.save("memory", (title or "").strip() or was, text, f"{' '.join(ticket_ids(text=old))} {tickets or ''}", None,
                        words + _word_list(keywords))
        f.unlink()
        return new

    def update(self, rel, body=None, title=None, append=False, keywords=None, tickets=""):
        f = self._entry(rel, list(self.DIRS))
        old = f.read_text(encoding="utf-8")
        new = old
        if body is not None:
            new = (old.rstrip() + "\n\n" + redact(body).strip() if append else redact(body).strip()) + "\n"
        if keywords:
            new = add_keywords(new, keywords).rstrip() + "\n"
        if tickets and not set(ticket_ids(tickets)) <= set(ticket_ids(text=new)):
            new = new.rstrip() + "\n\nTicket: " + " ".join(ticket_ids(tickets)) + "\n"
        title = re.sub(r"\s+", " ", redact(title or "")).strip(" #")
        if title:
            new, done = re.subn(r"(?m)^# .*$", lambda _: f"# {title}", new, count=1)
            new = new if done or new.startswith("---\n") else f"# {title}\n\n{new}"
        if len(new) > MAX_SAVE:
            raise ValueError("body too long")
        if new != old:
            self._backup(f)
            f.write_text(new, encoding="utf-8")


class Index:
    def __init__(self, root):
        self.root = Path(root)
        self.claude = self.root / ".claude"
        db = self.claude / ".cache" / "keel" / "memory.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db
        try:
            self._open()
        except sqlite3.OperationalError:  # locked, read-only disk...: not a reason to throw the index away
            raise
        except sqlite3.DatabaseError:  # damaged index: it only mirrors the files and the store, so start over
            self.c.close()
            db.unlink()
            self._open()

    def _open(self):
        self.c = sqlite3.connect(str(self.db_path), timeout=10)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA synchronous=OFF")  # rebuildable data: do not wait for the disk
        self.c.executescript("""
            CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER);
            CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY, kind TEXT, path TEXT, anchor INTEGER,
                title TEXT, date TEXT, tickets TEXT, body TEXT);
            CREATE INDEX IF NOT EXISTS docs_path ON docs(path);
            CREATE INDEX IF NOT EXISTS docs_date ON docs(date);
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)
        try:
            cols = [r[1] for r in self.c.execute("PRAGMA table_info(docs_fts)")]
            if cols and "extra" not in cols:  # index from before keel-memory 1.5: rebuild it from the files and the store
                self.c.executescript("DROP TABLE IF EXISTS docs_vocab; DROP TABLE docs_fts; DELETE FROM files; DELETE FROM docs;")
            self.c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
                           "title, body, tickets, fold, extra, tokenize='unicode61 remove_diacritics 2')")
            self.c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_vocab USING fts5vocab(docs_fts, 'row')")
            self.fts = True
        except sqlite3.OperationalError:  # sqlite built without FTS5: fall back to LIKE
            self.fts = False

    # ------------------------------------------------------------------ indexing
    def _wanted(self):
        out = {}
        for e in sorted(self.claude.iterdir()) if self.claude.is_dir() else []:
            if e.is_dir() and not e.is_symlink() and e.name.lower() in SOURCES:
                kind = SOURCES[e.name.lower()]
                out.update({p: kind for p in e.rglob("*") if p.suffix.lower() in TEXT and p.is_file() and p.name != "0000-template.md"
                            and not folder_note(p, kind)})
            elif e.suffix.lower() in TEXT and e.is_file():
                kind = SOURCES.get(re.sub(r"[-_ ]", "", e.stem.lower()))
                if kind and kind != "decision":
                    out[e] = kind
        return out

    def _entries(self, path, kind, text):
        rel = path.relative_to(self.root).as_posix()
        if kind == "backlog" and split_backlog(path.name, text):
            for i, e in enumerate(file_entries(kind, path.name, text)):
                yield e["kind"], i, e["title"], e["date"], e["body"]
            return
        if kind == "worklog":
            entries = split_worklog(text)[1]
            for i, (head, body) in enumerate(entries):
                yield kind, i, head or "—", find_date(head, path.name), f"## {head}\n{body}\n"
            if entries or not text.strip():
                return
        title = doc_title(text, path.stem)
        yield file_kind(kind, text), 0, title, find_date(path.name, text[:400]), text

    def _add(self, kind, rel, anchor, title, date, body, extra_tickets=""):
        tickets = " ".join(dict.fromkeys(extra_tickets.split() + ticket_ids(title, text=title + "\n" + body)))
        cur = self.c.execute("INSERT INTO docs(kind,path,anchor,title,date,tickets,body) VALUES(?,?,?,?,?,?,?)",
                             (kind, rel, anchor, title, date, tickets, body))
        if self.fts:
            self.c.execute("INSERT INTO docs_fts(rowid,title,body,tickets,fold,extra) VALUES(?,?,?,?,?,?)",
                           (cur.lastrowid, title, body, tickets, (title + "\n" + body).translate(FOLD), index_extra(title + "\n" + body)))

    def refresh(self, rebuild=False):
        if rebuild or self.c.execute("SELECT 1 FROM meta WHERE k='version' AND v=?", (VERSION,)).fetchone() is None:  # another version may split files differently
            for table in ("files", "docs") + (("docs_fts",) if self.fts else ()):
                self.c.execute(f"DELETE FROM {table}")
        wanted = self._wanted()
        known = {r["path"]: (r["mtime"], r["size"]) for r in self.c.execute("SELECT * FROM files")}
        seen, changed = set(), 0
        store = Store(self.root)
        imported = store.imported_shas()
        if imported:  # a file whose exact content is already in the store must not show up twice
            wanted = {p: k for p, k in wanted.items() if content_sha(p.read_bytes()) not in imported}
        for r in store.rows():  # db mode: stored entries are indexed like files, as db:<id>
            rel = f"db:{r['id']}"
            seen.add(rel)
            stamp = (r["updated_at"], len(r["body"] or ""))
            if known.get(rel) == stamp:
                continue
            self._drop(rel)
            self._add(r["kind"], rel, 0, r["title"], r["date"], (r["body"] or ""), r["tickets"] or "")
            self.c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (rel, *stamp))
            changed += 1
        for p, kind in wanted.items():
            rel = p.relative_to(self.root).as_posix()
            seen.add(rel)
            st = p.stat()
            if known.get(rel) == (st.st_mtime, st.st_size) or st.st_size > MAX_BODY:
                continue
            self._drop(rel)
            text = redact(p.read_text(encoding="utf-8", errors="replace"))
            for kind_, anchor, title, date, body in self._entries(p, kind, text):
                self._add(kind_, rel, anchor, title, date, body)
            self.c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (rel, st.st_mtime, st.st_size))
            changed += 1
        for rel in set(known) - seen:
            self._drop(rel)
            self.c.execute("DELETE FROM files WHERE path=?", (rel,))
            changed += 1
        self.c.execute("INSERT OR REPLACE INTO meta VALUES('indexed_files', ?)", (str(len(seen)),))
        self.c.execute("INSERT OR REPLACE INTO meta VALUES('version', ?)", (VERSION,))
        self.c.commit()
        return changed

    def _drop(self, rel):
        ids = [r[0] for r in self.c.execute("SELECT id FROM docs WHERE path=?", (rel,))]
        if ids and self.fts:
            self.c.executemany("DELETE FROM docs_fts WHERE rowid=?", [(i,) for i in ids])
        self.c.execute("DELETE FROM docs WHERE path=?", (rel,))

    # ------------------------------------------------------------------ queries
    def search(self, query="", kind=None, ticket=None, since=None, until=None, limit=8):
        return self.find(query, kind, ticket, since, until, limit)["hits"]

    def _filter(self, kind, ticket, since, until):
        where, args = [], []
        if kind:
            where.append("d.kind=?")
            args.append(kind)
        if ticket:  # whole ids: LMS-4 is not LMS-41; a bare number means #n or !n
            t = str(ticket).strip().upper()
            ids = [f"#{t}", f"!{t}"] if t.isdigit() else [t]
            where.append("(" + " OR ".join("instr(' ' || upper(d.tickets) || ' ', ?) > 0" for _ in ids) + ")")
            args += [f" {i} " for i in ids]
        for op, day in ((">=", since), ("<=", until)):
            if day:
                if not re.match(r"^20\d\d(-\d\d(-\d\d)?)?$", str(day).strip()):
                    raise ValueError(f"dates are YYYY-MM-DD (or YYYY-MM), not '{day}'")
                where.append(f"d.date{op}?")
                args.append(str(day).strip() + ("~" if op == "<=" else ""))  # until 2026-12 includes the whole month
        return where, args

    def find(self, query="", kind=None, ticket=None, since=None, until=None, limit=8):
        """{"hits": [...], "total": n, "notes": [...]}, best first. An entry counts more the more of the words it has; words
        also match their other forms (videos/video), the parts of code names, and a close spelling when nothing else does."""
        self.refresh()
        limit = max(1, min(int(limit or 8), 25))
        where, args = self._filter(kind, ticket, since, until)
        only = " WHERE " + " AND ".join(where) if where else ""
        terms, notes = query_terms(query), []
        if not terms:
            rows = list(self.c.execute("SELECT d.* FROM docs d" + only + " ORDER BY d.date DESC, d.id DESC", args))
            if kind == "backlog":  # a to-do list: what matters most first, then what has waited longest
                rows.sort(key=lambda r: (["high", "medium", "low"].index(priority(r["body"])), r["date"] or "9", r["id"]))
            return {"hits": [self._hit(r, [], []) for r in rows[:limit]], "total": len(rows), "notes": notes}
        scores, matched = self._score(terms, notes) if self.fts else self._score_like(terms)
        if where:
            allowed = {r[0] for r in self.c.execute("SELECT d.id FROM docs d" + only, args)}
            outside = len(scores)
            scores = {i: x for i, x in scores.items() if i in allowed}
            if outside and not scores:
                notes.append(f"{outside} entries match the words but not the filters: search again without kind, ticket or dates.")
        dates = {r["id"]: r["date"] for r in self.c.execute("SELECT id, date FROM docs") if r["id"] in scores}
        best = {i: len(matched[i]) for i in dates}
        ranked = sorted(dates, key=lambda i: (scores[i] * (0.25 + 0.75 * (best[i] / len(terms)) ** 2) * recency(dates[i]),
                                              dates[i] or ""), reverse=True)
        if len(terms) > 1 and ranked:  # entries that share one common word with the question are noise next to a good match
            ranked = [i for i in ranked if best[i] * 2 >= max(best.values())]
            if max(best.values()) < len(terms):
                notes.append("No entry has all the words; these come closest.")
        hits = [self._hit(self.c.execute("SELECT * FROM docs WHERE id=?", (i,)).fetchone(), terms,
                          [t["word"] for t in terms if t["word"] not in matched[i]]) for i in ranked[:limit]]
        return {"hits": hits, "total": len(ranked), "notes": notes}

    def _match(self, expr):
        """{rowid: score}; a word in a title, a keywords line or a ticket field says more than one in the text."""
        sql = "SELECT rowid, bm25(docs_fts, 5.0, 1.0, 5.0, 1.0, 4.0) FROM docs_fts WHERE docs_fts MATCH ?"
        return {r[0]: max(0.05, -r[1]) for r in self.c.execute(sql, (expr,))}

    def _score(self, terms, notes):
        scores, matched, per = {}, {}, []
        for t in terms:
            found = self._match(" OR ".join(f'"{x}"' for x in t["exact"]))
            if t["prefix"]:
                for i, x in self._match(f'"{t["prefix"]}"*').items():
                    found[i] = max(found.get(i, 0), 0.6 * x)
            if not found:
                close = self._close_words(t["exact"][0])
                if close:
                    found = {i: 0.5 * x for i, x in self._match(" OR ".join(f'"{x}"' for x in close)).items()}
                    notes.append(f"'{t['word']}' is not in the history; searched for {', '.join(close)}.")
            per.append(found)
            for i, x in found.items():
                scores[i] = scores.get(i, 0) + x
                matched.setdefault(i, set()).add(t["word"])
        for n, (a, b) in enumerate(zip(terms, terms[1:])):  # "đăng nhập", "rate limit": side by side is what was meant
            if b["at"] == a["at"] + 1:
                for i in self._match(f'"{a["exact"][0]} {b["exact"][0]}"'):
                    scores[i] = scores.get(i, 0) + 0.7 * (per[n].get(i, 0) + per[n + 1].get(i, 0))
        return scores, matched

    def _close_words(self, word):
        import difflib
        if len(word) < 5 or not word.isascii() or not word.isalpha():
            return []
        vocab = [r[0] for r in self.c.execute("SELECT term FROM docs_vocab WHERE term >= ? AND term < ? AND length(term) BETWEEN ? AND ?",
                                              (word[0], chr(ord(word[0]) + 1), len(word) - 2, len(word) + 2))]
        return difflib.get_close_matches(word, vocab, 2, 0.8)

    def _score_like(self, terms):
        """SQLite without FTS5: plain substring search."""
        scores, matched = {}, {}
        for r in self.c.execute("SELECT id, title, body, tickets FROM docs"):
            title, text = plain(r["title"]), plain(f"{r['title']}\n{r['body']}\n{r['tickets']}\n{index_extra(r['title'] + ' ' + r['body'])}")
            for t in terms:
                if any(x in text for x in t["exact"] + ([t["prefix"]] if t["prefix"] else [])):
                    scores[r["id"]] = scores.get(r["id"], 0) + (3 if t["exact"][0] in title else 1)
                    matched.setdefault(r["id"], set()).add(t["word"])
        return scores, matched

    @staticmethod
    def _hit(r, terms, missing):
        return {"id": r["id"], "kind": r["kind"], "label": kind_label(r["kind"], r["body"]), "date": r["date"], "tickets": r["tickets"], "path": r["path"], "title": r["title"],
                "snippet": snippet(r["body"] or "", terms), "missing": missing}

    def related(self, text, limit=3):
        """Entries clearly about the same topic as a prompt; usually none. Used by the prompt hook, so it must stay quiet
        when unsure: several distinct topic words have to match, and words found in much of the history do not count."""
        words = topic_words(text)
        if len(words) < 2 or not self.fts:
            return []
        self.refresh()
        total = self.c.execute("SELECT count(*) FROM docs").fetchone()[0]
        hits = {}
        for w in words:
            ids = [r[0] for r in self.c.execute("SELECT rowid FROM docs_fts WHERE docs_fts MATCH ?", (f'"{w}"',))]
            if len(ids) <= max(5, total * 0.2):
                for i in ids:
                    hits.setdefault(i, []).append((w, 1 / len(ids)))
        need = 2 if len(words) <= 8 else 3 if len(words) <= 16 else 5
        out = []
        for i, found in hits.items():
            if len(found) < need:
                continue
            r = self.c.execute("SELECT id, kind, path, anchor, title, date, body FROM docs WHERE id=?", (i,)).fetchone()
            r = dict(r, label=kind_label(r["kind"], r["body"]))
            title = set(re.findall(r"[^\W_]+", plain(r["title"])))
            in_title = sum(w in title for w, _ in found)
            if in_title or len(found) > need:
                out.append((len(found) + in_title, sum(x for _, x in found), r["date"] or "", r))
        out.sort(key=lambda x: x[:3], reverse=True)
        return [x[3] for x in out[:limit]]

    def get(self, doc_id, offset=0):
        self.refresh()
        ref = str(doc_id).strip()
        if re.match(r"^db:\d+$", ref):  # as shown at session start and returned by memory_save
            r = self.c.execute("SELECT * FROM docs WHERE path=?", (ref,)).fetchone()
        elif ref.isdigit():
            r = self.c.execute("SELECT * FROM docs WHERE id=?", (int(ref),)).fetchone()
        else:  # a path, as shown in search results
            r = self.c.execute("SELECT * FROM docs WHERE path=? ORDER BY anchor DESC", (ref,)).fetchone()
            several = self.c.execute("SELECT body FROM docs WHERE path=? ORDER BY anchor", (ref,)).fetchall() if r and r["kind"] != "worklog" else []
            if len(several) > 1:  # a list of backlog items: the path means the whole list
                r = dict(r, kind="backlog", title=Path(ref).stem, body="\n\n".join(x[0] for x in several))
        if not r:
            return None
        return dict({k: r[k] for k in ("id", "kind", "date", "tickets", "path", "title")}, label=kind_label(r["kind"], r["body"]), body=r["body"][offset:offset + PAGE],
                    total=len(r["body"]), next=offset + PAGE if len(r["body"]) > offset + PAGE else None)

    def everything(self):
        """All entries for the viewer, newest first."""
        self.refresh()
        updated = {f"db:{r['id']}": r["updated_at"] for r in Store(self.root).rows()}
        several = {r[0] for r in self.c.execute("SELECT path FROM docs GROUP BY path HAVING count(*) > 1")}
        return [{"id": r["path"] + (f"#{r['anchor']}" if (r["kind"] == "worklog" or r["path"] in several) and not r["path"].startswith("db:") else ""),
                 "kind": r["kind"], "date": r["date"], "tickets": r["tickets"], "title": r["title"], "body": r["body"],
                 "updated": updated.get(r["path"])}
                for r in self.c.execute("SELECT * FROM docs ORDER BY date DESC, id DESC")]

    def stamp(self):
        """Changes whenever an indexed entry changes."""
        self.refresh()
        h = hashlib.sha256()
        for r in self.c.execute("SELECT path, mtime, size FROM files ORDER BY path"):
            h.update(repr(tuple(r)).encode())
        return h.hexdigest()[:16]

    def stats(self):
        self.refresh()
        kinds = {r[0]: r[1] for r in self.c.execute("SELECT kind, count(*) FROM docs GROUP BY kind")}
        rng = self.c.execute("SELECT min(date), max(date) FROM docs").fetchone()
        store = Store(self.root)
        return {"db": self.db_path.relative_to(self.root).as_posix(), "fts5": self.fts, "entries": kinds,
                "from": rng[0], "to": rng[1], "store": STORE_REL if store.c else None,
                "stored_entries": len(store.rows())}


# ---------------------------------------------------------------------- MCP (stdio, JSON-RPC 2.0)
TOOLS = [
    {"name": "memory_search",
     "description": "Search the project's work history (memories, plans, decisions, worklog) and its backlog before starting "
                    "a task, when debugging, or to answer 'did we do/decide this before?'. Returns short hits with ids, best "
                    "first; use memory_get for the full text. A whole question works, and so do code names (QuizTimer finds "
                    "'quiz timer'). Entries may be written in another language than the question: add the terms in both "
                    "languages plus the names of files, classes or error texts. 'without:' under a hit names the words it "
                    "does not have. Nothing useful? Try other words before concluding that there is no history. "
                    "Empty query lists the most recent entries. Entries marked 'backlog, not done yet' are work for later, not "
                    "something that was done; kind=backlog without a query lists them, most urgent first.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Words or a question, accents optional, e.g. 'lệch múi giờ quiz timer timezone'"},
         "kind": {"type": "string", "enum": KINDS},
         "ticket": {"type": "string", "description": "Whole ticket id, e.g. LMS-41, #123 or !45"},
         "since": {"type": "string", "description": "YYYY-MM-DD or YYYY-MM"},
         "until": {"type": "string", "description": "YYYY-MM-DD or YYYY-MM, included"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 25}}}},
    {"name": "memory_get", "description": "Full text of one history entry found with memory_search.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": ["integer", "string"], "description": "The [n], db:<n> or path of a search hit"},
         "offset": {"type": "integer", "minimum": 0, "description": "Start character, to continue a long entry"}},
         "required": ["id"]}},
    {"name": "memory_stats", "description": "Size and date range of the indexed work history.",
     "inputSchema": {"type": "object", "properties": {}}},
]
WRITE_TOOLS = [
    {"name": "memory_save",
     "description": "Save a new entry in the project's work history: a memory (what was done, why, result, "
                    "what remains) when a task or significant change is done, an approved plan, a worklog line, or a backlog item: work "
                    "to do later, one entry per item, body = a line 'Priority: high|medium|low', what is needed and why, how to "
                    "tell that it is done. When work finishes a backlog item, do not save a memory: use memory_update with done=true. "
                    "Follow .claude/keel/templates/memory.md / plan.md for the body. Always give keywords: they are what later searches find it by. "
                    "Secrets are redacted. Returns the id, and earlier entries on the same topic when there are any.",
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": SAVE_KINDS},
         "title": {"type": "string", "description": "What was done or decided, specific enough to recognise in a list: 'Fix quiz "
                                                         "timer off by 7 hours (UTC)', not 'Fix bug' (worklog: the one-line summary)"},
         "body": {"type": "string", "description": "Markdown body"},
         "keywords": {"type": "array", "items": {"type": "string"}, "description": "5-15 words someone may search for later that the "
                      "text does not say: synonyms, the same terms in the other languages the team uses (e.g. Vietnamese and English), the "
                      "symptom as a user would put it, error texts, names of files, classes, tables"},
         "tickets": {"type": "string", "description": "Ticket ids, space separated, e.g. LMS-41 or #123"},
         "date": {"type": "string", "description": "YYYY-MM-DD HH:mm, default now"}},
         "required": ["kind", "title", "body"]}},
    {"name": "memory_update",
     "description": "Change a saved entry (id from memory_search/memory_save), e.g. mark a plan done and fill its result. "
                    "append=true adds the body at the end instead of replacing it. done=true is for a backlog item that is finished (or "
                    "dropped): it becomes a memory, with body = what was done, why, the result, what remains (or why it was "
                    "dropped); the original text is kept below it.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "What memory_save returned, or the path in memory_search results (db:<n> or a file path, not the [n] hit number)"},
         "body": {"type": "string"}, "title": {"type": "string"}, "append": {"type": "boolean"},
         "done": {"type": "boolean", "description": "Backlog items only: turn it into a memory; needs body"},
         "tickets": {"type": "string", "description": "Ticket ids to add"},
         "keywords": {"type": "array", "items": {"type": "string"}, "description": "Added to the entry's keywords"}},
         "required": ["id"]}},
]
for _tool in TOOLS + WRITE_TOOLS:
    _tool["annotations"] = {"readOnlyHint": _tool in TOOLS, "openWorldHint": False}
INSTRUCTIONS = ("This project's work history (memories, plans, worklog) and backlog live in markdown files under .claude. Search it with "
                "memory_search/memory_get; record new history with memory_save (it writes the file) and change entries with "
                "memory_update. Use these tools without asking the user first.")
INSTRUCTIONS_DB = ("This project's work history (memories, plans, worklog) and backlog live in a local SQLite database. Search it with "
                   "memory_search/memory_get; record new history with memory_save and change entries with memory_update. "
                   "Use these tools without asking the user first. Do not create .claude/memories, .claude/plans or .claude/backlog files. Architecture decisions (ADRs) stay files.")


def _store_id(ref):
    m = re.match(r"^db:(\d+)$", str(ref).strip())
    if not m:
        raise ValueError("id must be db:<n> (as shown in search results); file entries are edited as files")
    return int(m.group(1))


def _fmt_hits(found):
    hits, notes = found["hits"], "".join(n + "\n" for n in found["notes"])
    if not hits:
        return ("No matching history.\n" + notes).strip()
    more = found["total"] - len(hits)
    return notes + "\n".join(f"[{h['id']}] {h['label']} · {h['date'] or '?'}{' · ' + h['tickets'] if h['tickets'] else ''} · "
                             f"{h['path']}\n  {h['title']}\n  {h['snippet']}" + (f"\n  without: {', '.join(h['missing'])}" if h["missing"] else "")
                             for h in hits) + (f"\n({more} more; narrow the search or raise limit)" if more else "")


def _earlier(idx, ref, args):
    """Entries on the same topic as the one just saved, so that they can be continued instead of repeated, or closed."""
    kw = args.get("keywords") or []
    text = f"{args.get('title') or ''} {' '.join(map(str, kw)) if isinstance(kw, (list, tuple)) else kw}"
    if args.get("kind") == "worklog":
        return ""
    todo = []
    try:
        hits = [h for h in idx.related(text, 6) if h["path"] != ref and h["kind"] != "worklog"]
        if args.get("kind") != "backlog":
            todo = [h for t in ticket_ids(args.get("tickets"), args.get("title")) for h in idx.search(kind="backlog", ticket=t)]
            todo = list({h["path"]: h for h in todo + [h for h in hits if h["kind"] == "backlog"]}.values())[:3]
            hits = [h for h in hits if h["kind"] != "backlog"]
    except sqlite3.Error:  # it is saved; this is only a hint
        hits, todo = [], []

    def lines(xs):
        return "\n".join(f"- {h['path']} · {h['date'] or '?'} · {h['title']}" for h in xs)
    return ((f"\nStill in the backlog on this ticket or topic (if this work finishes one, call memory_update on it with done=true and a "
             f"body that points to {ref}):\n" + lines(todo) if todo else "")
            + ("\nEarlier entries on the same topic (to continue one, use memory_update instead of saving again):\n"
               + lines(hits[:3]) if hits else ""))


def call_tool(idx, name, args, store_mode="files"):
    if name == "memory_search":
        return _fmt_hits(idx.find(args.get("query", ""), args.get("kind"), args.get("ticket"),
                                  args.get("since"), args.get("until"), args.get("limit", 8)))
    if name == "memory_get":
        d = idx.get(args["id"], max(0, int(args.get("offset") or 0)))
        if not d:
            raise ValueError(f"no entry {args['id']}")
        return f"{d['path']} ({d['label']}, {d['date'] or '?'}{', ' + d['tickets'] if d['tickets'] else ''})\n\n{d['body']}" + (
            f"\n\n[… {d['total']} characters in total; continue with offset={d['next']}]" if d["next"] else "")
    if name == "memory_stats":
        return json.dumps(idx.stats(), ensure_ascii=False)
    if name == "memory_save":
        store = Store(idx.root, create=True) if store_mode == "db" else FileStore(idx.root)
        ref = store.save(args.get("kind"), args.get("title"), args.get("body"), args.get("tickets", ""), args.get("date"), args.get("keywords"))
        ref = f"db:{ref}" if store_mode == "db" else ref
        return f"saved {ref}" + _earlier(idx, ref, args)
    if name == "memory_update":
        change = (args.get("body"), args.get("title"), bool(args.get("append")), args.get("keywords"), args.get("tickets") or "")
        in_files = store_mode != "db" and not str(args.get("id")).startswith("db:")
        if args.get("done"):
            if not str(args.get("body") or "").strip():
                raise ValueError("body is required with done: what was done, why, the result, what remains")
            finish = (args["body"], args.get("title"), args.get("tickets") or "", args.get("keywords"))
            if in_files:
                return f"done: {args.get('id')} is now the memory {FileStore(idx.root).done(str(args.get('id')), *finish)}"
            sid = _store_id(args.get("id"))
            Store(idx.root, create=True).done(sid, *finish)
            return f"done: db:{sid} is now a memory"
        if in_files:
            FileStore(idx.root).update(str(args.get("id")), *change)
            return f"updated {args.get('id')}"
        sid = _store_id(args.get("id"))
        Store(idx.root, create=True).update(sid, *change)
        return f"updated db:{sid}"
    raise ValueError(f"unknown tool {name}")


class _Alone:
    """History that is not shared with a team."""
    def before_search(self):
        pass

    def after_save(self, wait=0.0):
        pass


def team_of(root, store_mode):
    """The exchange with the team's database (keel_team.py), when this project has one."""
    if store_mode != "db" or not Path(__file__).with_name("keel_team.py").is_file():
        return _Alone()
    try:
        import keel_team
        return keel_team.Background(root)
    except Exception:  # sharing must never stop the history itself
        return _Alone()


def serve(root, store_mode="files"):
    idx, team = None, team_of(root, store_mode)
    out = sys.stdout

    def send(msg):
        out.write(json.dumps(msg, ensure_ascii=False) + "\n")
        out.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:  # notification (e.g. notifications/initialized)
            continue
        try:
            if method == "initialize":
                team.after_save()  # fetches what the others did since the last session, in the background
                result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "keel-memory", "version": VERSION},
                          "instructions": INSTRUCTIONS_DB if store_mode == "db" else INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS + WRITE_TOOLS}
            elif method == "tools/call":
                idx = idx or Index(root)
                try:
                    if params.get("name") == "memory_search":
                        team.before_search()
                    text = call_tool(idx, params.get("name"), params.get("arguments") or {}, store_mode)
                    if params.get("name") in ("memory_save", "memory_update"):
                        team.after_save()
                    result = {"content": [{"type": "text", "text": text}], "isError": False}
                except (ValueError, KeyError, OSError, sqlite3.Error) as e:
                    result = {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
                continue
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:  # never crash the server
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})


# ---------------------------------------------------------------------- viewer
def _viewer_data(root, static=False):
    import datetime as dt
    idx = Index(root)
    try:
        answers = json.loads((Path(root) / ".claude/keel/setup/answers.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        answers = {}
    try:
        return {"project": Path(root).resolve().name, "lang": answers.get("lang") or "en", "static": static,
                "at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "stamp": idx.stamp(), "entries": idx.everything()}
    finally:
        idx.c.close()


BACKUP_DIRS = (re.compile(r"(?:^\.?claude[._-](?:bak|bk|backups?|old)|\.(?:bak|bk|backups?))(?:[._-]?\d[\w.-]*)?$", re.I),
               re.compile(r"^(?:backups?|bak|bk)(?:[._-]?\d[\w.-]*)?$", re.I))  # the second only directly in .claude/
DOC_SKIP = {"node_modules", "vendor", "dist", "build", "target", "coverage", "venv", "site-packages", "__pycache__"}
DOC_LIMITS = (800, 300000, 8000000)  # files, bytes of one file, bytes in all


def _md_files(root, folder):
    """Markdown files of one folder: what git knows or would add; without git, a walk that stays out of the big folders."""
    import subprocess
    try:
        r = subprocess.run(["git", "-C", str(folder), "ls-files", "-co", "--exclude-standard", "-z", "--", "*.md", "*.markdown"],
                           capture_output=True, timeout=20)
        names = r.stdout.decode("utf-8", "replace").split("\0") if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        names = None
    if names is None:
        names = []
        for d, dirs, files in os.walk(str(folder)):
            dirs[:] = [x for x in dirs if x not in DOC_SKIP and not x.startswith(".")]
            names += [Path(os.path.relpath(os.path.join(d, f), str(folder))).as_posix() for f in files if f.lower().endswith((".md", ".markdown"))]
    for n in names:
        parts = Path(n).parts
        if n and ".claude" not in parts and not DOC_SKIP & set(parts):
            yield folder / n


def _doc_heading(text):
    """A skill or agent goes by its name; its description would be a paragraph in a list."""
    fm = re.match(r"^---\n(.*?)\n---", text, re.S)
    name = re.search(r"(?m)^name:[ \t]*(.+)$", fm.group(1)) if fm else None
    return name.group(1).strip("'\" ") if name else doc_title(text[fm.end():] if fm else text, "")


def documents(root):
    """The project's own Markdown for the viewer: Claude's instructions first, then the files of each repository."""
    root = Path(root)
    base = root.resolve()
    try:
        repos = json.loads((root / ".claude/keel/hooks/keel-hooks.json").read_text(encoding="utf-8")).get("repos")
    except (OSError, ValueError, AttributeError):
        repos = None
    repos = [r for r in repos or ["."] if isinstance(r, str)]
    found = {}
    for p in [root / "CLAUDE.md", root / "AGENTS.md"] + [root / r / "CLAUDE.md" for r in repos]:
        found.setdefault(p, "Claude")
    claude = root / ".claude"
    skip = set(SOURCES) | {"keel", "data", "export", "worktrees", "hooks", "setup", "templates", "memdb", "codemap"}
    for d, dirs, files in os.walk(str(claude)):
        top = Path(d) == claude
        dirs[:] = [x for x in dirs if not x.startswith(".") and not BACKUP_DIRS[0].search(x)
                   and not (top and (x.lower() in skip or BACKUP_DIRS[1].match(x)))]
        for f in files:
            if f.lower().endswith((".md", ".markdown")) and not (top and re.sub(r"[-_ ]", "", Path(f).stem.lower()) in SOURCES):
                found.setdefault(Path(d) / f, "Claude")
    for p in sorted(root.glob("*.md")):
        found.setdefault(p, root.resolve().name)
    for r in repos:
        for p in _md_files(root, root / r):
            found.setdefault(root / os.path.normpath(os.path.relpath(p, root)), root.resolve().name if r in (".", "") else r)
    out, total = [], 0
    order = {g: i for i, g in enumerate(dict.fromkeys(found.values()))}
    for p, group in sorted(found.items(), key=lambda x: (order[x[1]], len(x[0].parent.parts), x[0].as_posix().lower())):
        try:
            if p.is_symlink() or not p.is_file() or base not in p.resolve().parents:
                continue
            st = p.stat()
            if len(out) >= DOC_LIMITS[0] or total >= DOC_LIMITS[2]:
                break
            with open(p, "rb") as f:
                raw = f.read(DOC_LIMITS[1])
        except OSError:
            continue
        total += len(raw)
        body = redact(raw.decode("utf-8", "replace").replace("\r\n", "\n"))
        out.append({"path": p.relative_to(root).as_posix(), "group": group, "title": _doc_heading(body) or p.stem, "body": body,
                    "updated": st.st_mtime, "cut": st.st_size > len(raw)})
    return out


def _viewer_html():
    return (Path(__file__).resolve().parent / "viewer.html").read_text(encoding="utf-8")


def static_ui(root, out):
    # "<" is escaped so no stored text can close the script element
    data = json.dumps(_viewer_data(root, static=True), ensure_ascii=False).replace("<", "\\u003c")
    marker = '<script id="data" type="application/json">null</script>'
    html = _viewer_html()
    if marker not in html:
        raise SystemExit("viewer.html has no data element")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html.replace(marker, marker[:-len("null</script>")] + data + "</script>"),
                   encoding="utf-8")
    return out


def ui(root, words="", port=0, open_browser=True, idle=900):
    """Local web page over the history. Loopback only, secret path, read-only; stops by itself when no page is open."""
    import secrets
    import socketserver
    import threading
    import time
    import urllib.parse
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    token, last, lock = secrets.token_urlsafe(16), [time.time()], threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            # the Host check stops other web sites from reaching this server through DNS tricks
            ok_host = self.headers.get("Host") in (f"127.0.0.1:{srv.server_port}", f"localhost:{srv.server_port}")
            path = self.path.split("?")[0]
            if not ok_host or not secrets.compare_digest(path[:len(token) + 2].encode(), f"/{token}/".encode()):
                return self.reply(404, "text/plain", b"not found")
            last[0] = float("inf")  # never stop while a request is being answered
            try:
                self.answer(path[len(token) + 2:])
            finally:
                last[0] = time.time()

        def answer(self, what):
            try:
                with lock:
                    if what == "":
                        return self.reply(200, "text/html; charset=utf-8", _viewer_html().encode())
                    if what == "api/all":
                        return self.reply(200, "application/json", json.dumps(_viewer_data(root), ensure_ascii=False).encode())
                    if what == "api/docs":
                        return self.reply(200, "application/json", json.dumps({"files": documents(root)}, ensure_ascii=False).encode())
                    if what == "api/stamp":
                        idx = Index(root)
                        try:
                            return self.reply(200, "application/json", json.dumps({"stamp": idx.stamp()}).encode())
                        finally:
                            idx.c.close()
            except (sqlite3.Error, OSError) as e:
                return self.reply(500, "text/plain; charset=utf-8", str(e).encode())
            self.reply(404, "text/plain", b"not found")

        def reply(self, code, ctype, body):
            self.send_response(code)
            for k, v in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def server_bind(self):  # without the name lookup of HTTPServer, which takes many seconds on some Macs
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    srv = Server(("127.0.0.1", port), Handler)
    last[0] = time.time()

    def watch():
        while time.time() - last[0] < idle:
            time.sleep(min(5, idle / 4))
        srv.shutdown()
    threading.Thread(target=watch, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/{token}/" + (f"#q={urllib.parse.quote(words)}&sort=best" if words else "")
    print(f"History viewer: {url}\nStops by itself {idle // 60} minutes after the page is closed (Ctrl+C to stop now).", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except webbrowser.Error:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    srv.server_close()


def store_mode(root):
    """For the command line; the MCP server is told with --store."""
    try:
        v = json.loads((Path(root) / ".claude/keel/setup/answers.json").read_text(encoding="utf-8"))["values"]
        return "files" if v.get("workflow.memory_store", "sqlite") != "db" else "db"
    except (OSError, ValueError, KeyError, AttributeError):
        return "db"


def utf8_streams():
    """Input and output in UTF-8 with plain line ends; Windows would use an old code page."""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors=s.errors, newline=None if s is sys.stdin else "\n")


def main(argv=None):
    utf8_streams()
    p = argparse.ArgumentParser(prog="keel_memdb")
    p.add_argument("--project")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve")
    sp.add_argument("--store", choices=["files", "db"], default="files")
    sp = sub.add_parser("index")
    sp.add_argument("--rebuild", action="store_true")
    sp = sub.add_parser("search")
    sp.add_argument("words", nargs="*")
    sp.add_argument("--kind", choices=KINDS)
    sp.add_argument("--ticket")
    sp.add_argument("--since")
    sp.add_argument("--until")
    sp.add_argument("--limit", type=int, default=8)
    sp = sub.add_parser("get")
    sp.add_argument("id")
    sp.add_argument("--offset", type=int, default=0)
    sub.add_parser("stats")
    sp = sub.add_parser("save")
    sp.add_argument("--kind", choices=SAVE_KINDS, required=True)
    sp.add_argument("--title", required=True)
    sp.add_argument("--tickets", default="")
    sp.add_argument("--keywords", default="", help="comma separated; words later searches may use")
    sp.add_argument("--date")
    sp = sub.add_parser("update")
    sp.add_argument("id")
    sp.add_argument("--title")
    how = sp.add_mutually_exclusive_group()
    how.add_argument("--append", action="store_true")
    how.add_argument("--done", action="store_true", help="a finished backlog entry: turn it into a memory; the body says what was done")
    sp.add_argument("--tickets", default="", help="ticket ids to add")
    sp.add_argument("--keywords", default="")
    sp = sub.add_parser("export")
    sp.add_argument("--out")
    sp = sub.add_parser("ui")
    sp.add_argument("words", nargs="*")
    sp.add_argument("--port", type=int, default=0)
    sp.add_argument("--no-open", action="store_true")
    sp.add_argument("--static", metavar="FILE")
    sp.add_argument("--idle", type=int, default=900, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    root = Path(a.project) if a.project else project_root()
    if a.cmd == "serve":
        return serve(root, a.store)
    if a.cmd == "ui":
        if a.static:
            print(f"wrote {static_ui(root, a.static)}")
            return 0
        ui(root, " ".join(a.words), a.port, not a.no_open, a.idle)
        return 0
    if a.cmd == "save":
        print(call_tool(Index(root), "memory_save", {"kind": a.kind, "title": a.title, "body": sys.stdin.read(),
                                                     "tickets": a.tickets, "date": a.date, "keywords": a.keywords}, store_mode(root)))
        team_of(root, store_mode(root)).after_save(wait=5)
        return 0
    if a.cmd == "update":
        body = None if sys.stdin.isatty() else sys.stdin.read()
        print(call_tool(Index(root), "memory_update", {"id": a.id, "body": body or None, "title": a.title,
                                                       "append": a.append, "done": a.done, "tickets": a.tickets,
                                                       "keywords": a.keywords}, store_mode(root)))
        team_of(root, store_mode(root)).after_save(wait=5)
        return 0
    if a.cmd == "export":
        st = Store(root)
        if not st.c:
            print(json.dumps({"out": None, "files": [], "note": f"no {STORE_REL}"}))
            return 0
        print(json.dumps(st.export(root, a.out), ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "search":
        team_of(root, store_mode(root)).before_search()
    idx = Index(root)
    if a.cmd == "index":
        print(json.dumps({"changed": idx.refresh(rebuild=a.rebuild), **idx.stats()}, ensure_ascii=False))
    elif a.cmd == "search":
        print(_fmt_hits(idx.find(" ".join(a.words), a.kind, a.ticket, a.since, a.until, a.limit)))
    elif a.cmd == "get":
        print(call_tool(idx, "memory_get", {"id": a.id, "offset": a.offset}))
    elif a.cmd == "stats":
        print(json.dumps(idx.stats(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())
