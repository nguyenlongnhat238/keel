#!/usr/bin/env python3
"""keel-memory: SQLite (FTS5) search index over the project's work history, served as a local MCP server (stdio).

Two storage modes (chosen at setup):
  files  - .claude/memories, .claude/plans, .claude/decisions and .claude/WORKLOG.md (one entry per "## " heading)
           are the source of truth; memory_save / `save` writes such a file, and files written by hand count as well.
  db     - entries are saved with memory_save / `save` into .claude/data/history.db (the store, gitignored, never
           rebuilt); `export` writes them back out as markdown. Files that exist are still indexed.
Either way the search index lives in .claude/.cache/keel/memory.db (gitignored, rebuildable) and is refreshed
incrementally on every call.

Usage:
  keel_memdb.py serve                     MCP server on stdin/stdout (used by .mcp.json)
  keel_memdb.py index [--rebuild]         refresh the index
  keel_memdb.py search <words> [--kind K] [--ticket T] [--since YYYY-MM-DD] [--limit N]
  keel_memdb.py get <id>
  keel_memdb.py stats
  keel_memdb.py save --kind memory|plan|worklog --title T [--tickets "A-1 B-2"] [--date "YYYY-MM-DD HH:mm"] < body
  keel_memdb.py update <id> [--title T] [--append] < body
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

VERSION = "1.4.0"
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
SOURCES = [("memory", "memories"), ("plan", "plans"), ("decision", "decisions")]
KINDS = ["memory", "plan", "decision", "worklog"]
SAVE_KINDS = ["memory", "plan", "worklog"]  # decisions (ADRs) stay files: they are reviewed like code
STORE_REL = ".claude/data/history.db"
MAX_SAVE = 200_000
MAX_IMPORT = 2_000_000  # existing files may be longer than what an agent is allowed to save
PAGE = 20_000  # characters memory_get returns per call
MAX_BODY = 20_000_000  # WORKLOG grows forever; entries are split, so size is fine
DATE_RE = re.compile(r"(20\d\d)[-_.]?(\d\d)[-_.]?(\d\d)")
TICKET_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")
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


def redact(text):
    for r in SECRET_RES:
        text = r.sub("[REDACTED]", text)
    return text


def find_date(*texts):
    for t in texts:
        m = DATE_RE.search(t or "")
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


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
    dated = {n: len(re.findall(r"(?m)^#{%d} .*20\d\d[-_./]?\d\d" % n, text)) for n in (1, 2, 3)}
    level = 2 if dated[2] or not any(dated.values()) else max(dated, key=dated.get)
    parts = re.split(r"(?m)^(?=#{%d} )" % level, text)
    mark = "#" * level + " "
    entries = [(p.splitlines()[0][len(mark):].strip(), "\n".join(p.splitlines()[1:]).strip()) for p in parts if p.startswith(mark)]
    head = "" if not parts or parts[0].startswith(mark) else parts[0]
    return head, entries


def file_entries(kind, name, text):
    """What one history file becomes in the store: dicts with kind, title, date, body. Nothing of the text is dropped."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    if not text.strip():
        return []
    if kind != "worklog":
        return [{"kind": kind, "title": doc_title(text, Path(name).stem), "date": find_date(name, text[:400]), "body": text.strip()}]
    head, entries = split_worklog(text)
    out = [{"kind": "worklog", "title": t or "—", "date": find_date(t) or find_date(name), "body": b} for t, b in entries]
    # keep an introduction that says something beyond the title line and keel's own "Each entry: ..." hint
    intro = [ln for ln in head.splitlines() if ln.strip() and not ln.startswith("# ")
             and not re.match(r"^(Each entry|Mỗi mục): `## YYYY", ln)]
    if intro:
        out.insert(0, {"kind": "memory" if entries else "worklog", "title": doc_title(head, Path(name).stem),
                       "date": find_date(name, head), "body": head.strip()})
    return out


class Store:
    """The persistent history database used in 'db' mode. Unlike the index it is never rebuilt or deleted."""

    def __init__(self, root, create=False):
        self.path = Path(root) / STORE_REL
        self.c = None
        if self.path.is_file() or create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.c = sqlite3.connect(str(self.path), timeout=10)
            self.c.row_factory = sqlite3.Row
            self.c.execute("CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,"
                           " title TEXT NOT NULL, date TEXT, tickets TEXT, body TEXT, created_at REAL, updated_at REAL)")
            cols = {r[1] for r in self.c.execute("PRAGMA table_info(entries)")}
            for col in ("source", "src_sha"):  # added in 1.3: where an imported entry came from
                if col not in cols:
                    self.c.execute(f"ALTER TABLE entries ADD COLUMN {col} TEXT")
            self.c.commit()

    def imported_shas(self):
        return {r[0] for r in self.c.execute("SELECT DISTINCT src_sha FROM entries WHERE src_sha IS NOT NULL")} if self.c else set()

    def import_file(self, kind, source, raw):
        """Import one history file (bytes). All or nothing; entries already stored are not added twice."""
        import time
        entries, added, redacted = file_entries(kind, Path(source).name, raw.decode("utf-8")), 0, False
        sha, now = hashlib.sha256(raw).hexdigest(), time.time()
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
                tickets = " ".join(dict.fromkeys(TICKET_RE.findall(f"{e['title']}\n{e['body']}")))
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

    def save(self, kind, title, body, tickets="", date=None):
        import time
        if kind not in SAVE_KINDS:
            raise ValueError(f"kind must be one of {SAVE_KINDS} (decisions/ADRs stay files)")
        title, body = redact((title or "").strip()), redact(body or "")
        if not title:
            raise ValueError("title is required")
        if len(body) > MAX_SAVE:
            raise ValueError(f"body too long ({len(body)} chars, max {MAX_SAVE})")
        found = TICKET_RE.findall((tickets or "").upper()) + TICKET_RE.findall(f"{title} {body[:2000]}")
        tickets = " ".join(dict.fromkeys(found))
        stamp = self._stamp(date)
        if kind == "worklog":  # same shape as a WORKLOG.md heading
            title = f"{stamp}, {tickets.split()[0] if tickets else '—'}, {title}"
        now = time.time()
        cur = self.c.execute("INSERT INTO entries(kind,title,date,tickets,body,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                             (kind, title, stamp[:10], tickets, body, now, now))
        self.c.commit()
        return cur.lastrowid

    def update(self, entry_id, body=None, title=None, append=False):
        import time
        r = self.row(entry_id)
        if not r:
            raise ValueError(f"no stored entry {entry_id}")
        new_body = r["body"] or ""
        if body is not None:
            new_body = (new_body.rstrip() + "\n\n" + redact(body)) if append else redact(body)
        if len(new_body) > MAX_SAVE:
            raise ValueError("body too long")
        self.c.execute("UPDATE entries SET body=?, title=?, updated_at=? WHERE id=?",
                       (new_body, redact(title.strip()) if title else r["title"], time.time(), int(entry_id)))
        self.c.commit()

    def export(self, root, out=None):
        import datetime as dt
        root = Path(root)
        out = Path(out) if out else root / ".claude" / "export" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        written, worklog = [], []

        def shown_path(p):
            try:
                return str(p.resolve().relative_to(root.resolve()))
            except ValueError:  # --out outside the project
                return str(p)
        for r in self.rows():
            if r["kind"] == "worklog":
                worklog.append(f"## {r['title']}\n{(r['body'] or '').strip()}\n")
                continue
            slug = re.sub(r"[^a-z0-9]+", "-", r["title"].lower().translate(FOLD)).strip("-")[:48] or f"entry-{r['id']}"
            sub = {"memory": "memories", "plan": "plans"}.get(r["kind"], r["kind"] + "s")
            f = out / sub / f"{(r['date'] or 'undated')}_{r['id']:04d}-{slug}.md"
            if r["source"] and not (out / sub / Path(r["source"]).name).exists():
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


class FileStore:
    """memory_save / memory_update in 'files' mode. Writes markdown in the history folders and nowhere else: saving never
    replaces a file, and updating one first copies it to .claude/.backup/history/."""
    DIRS = {"memory": "memories", "plan": "plans"}

    def __init__(self, root):
        self.root, self.claude = Path(root), Path(root) / ".claude"

    def save(self, kind, title, body, tickets="", date=None):
        if kind not in SAVE_KINDS:
            raise ValueError(f"kind must be one of {SAVE_KINDS} (write decisions/ADRs as files)")
        title, body = re.sub(r"\s+", " ", redact(title or "")).strip(" #"), redact(body or "").strip()
        if not title:
            raise ValueError("title is required")
        if len(body) > MAX_SAVE:
            raise ValueError(f"body too long ({len(body)} chars, max {MAX_SAVE})")
        found = list(dict.fromkeys(TICKET_RE.findall((tickets or "").upper()) + TICKET_RE.findall(title)))
        stamp = Store._stamp(date)
        if kind == "worklog":
            f = self.claude / "WORKLOG.md"
            old = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""
            head = f"## {stamp}, {found[0] if found else '—'}, {title}"
            body = re.sub(r"(?m)^#{1,2} ", "### ", body)  # a "## " line would start another entry
            more = "" if set(found[1:]) <= set(TICKET_RE.findall(body)) else "Tickets: " + " ".join(found) + "\n"
            with open(f, "a", encoding="utf-8") as out:
                out.write(("" if old else "# Worklog\n") + ("\n" if not old or old.endswith("\n") else "\n\n")
                          + head + "\n" + more + (body + "\n" if body else ""))
            return ".claude/WORKLOG.md"
        if not re.match(r"(---\n|# )", body):
            body = f"# {title}\n\n{body}"
        if found and not set(found) <= set(TICKET_RE.findall(body)):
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

    def update(self, rel, body=None, title=None, append=False):
        import shutil
        import time
        f = (self.root / rel).resolve()
        if f.suffix != ".md" or f.parent not in [(self.claude / d).resolve() for d in self.DIRS.values()]:
            raise ValueError("only memories and plans can be updated; for the worklog, save a new entry")
        if not f.is_file():
            raise ValueError(f"no entry {rel}")
        old = f.read_text(encoding="utf-8")
        new = old
        if body is not None:
            new = (old.rstrip() + "\n\n" + redact(body).strip() if append else redact(body).strip()) + "\n"
        title = re.sub(r"\s+", " ", redact(title or "")).strip(" #")
        if title:
            new, done = re.subn(r"(?m)^# .*$", lambda _: f"# {title}", new, count=1)
            new = new if done or new.startswith("---\n") else f"# {title}\n\n{new}"
        if len(new) > MAX_SAVE:
            raise ValueError("body too long")
        if new != old:
            bak = self.claude / ".backup" / "history"
            bak.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, bak / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1000000:06d}-{f.name}")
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
            if cols and "fold" not in cols:  # index from keel-memory 1.0: rebuild with the folded column
                self.c.executescript("DROP TABLE docs_fts; DELETE FROM files; DELETE FROM docs;")
            self.c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
                           "title, body, tickets, fold, tokenize='unicode61 remove_diacritics 2')")
            self.fts = True
        except sqlite3.OperationalError:  # sqlite built without FTS5: fall back to LIKE
            self.fts = False

    # ------------------------------------------------------------------ indexing
    def _wanted(self):
        out = {}
        for kind, sub in SOURCES:
            d = self.claude / sub
            if d.is_dir():
                for p in d.rglob("*.md"):
                    if p.is_file() and p.name != ".gitkeep":
                        out[p] = kind
        wl = self.claude / "WORKLOG.md"
        if wl.is_file():
            out[wl] = "worklog"
        return out

    def _entries(self, path, kind, text):
        rel = path.relative_to(self.root).as_posix()
        if kind == "worklog":
            parts = re.split(r"(?m)^(?=## )", text)
            for i, part in enumerate(p for p in parts if p.startswith("## ")):
                head = part.splitlines()[0][3:].strip()
                yield rel, i, head, find_date(head), part
            return
        title = doc_title(text, path.stem)
        yield rel, 0, title, find_date(path.name, text[:400]), text

    def _add(self, kind, rel, anchor, title, date, body, extra_tickets=""):
        tickets = " ".join(dict.fromkeys(extra_tickets.split() + TICKET_RE.findall(title + "\n" + body)))
        cur = self.c.execute("INSERT INTO docs(kind,path,anchor,title,date,tickets,body) VALUES(?,?,?,?,?,?,?)",
                             (kind, rel, anchor, title, date, tickets, body))
        if self.fts:
            self.c.execute("INSERT INTO docs_fts(rowid,title,body,tickets,fold) VALUES(?,?,?,?,?)",
                           (cur.lastrowid, title, body, tickets, (title + "\n" + body).translate(FOLD)))

    def refresh(self, rebuild=False):
        if rebuild:
            self.c.executescript("DELETE FROM files; DELETE FROM docs;" + (" DELETE FROM docs_fts;" if self.fts else ""))
        wanted = self._wanted()
        known = {r["path"]: (r["mtime"], r["size"]) for r in self.c.execute("SELECT * FROM files")}
        seen, changed = set(), 0
        store = Store(self.root)
        imported = store.imported_shas()
        if imported:  # a file whose exact content is already in the store must not show up twice
            wanted = {p: k for p, k in wanted.items() if hashlib.sha256(p.read_bytes()).hexdigest() not in imported}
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
            for rel_, anchor, title, date, body in self._entries(p, kind, text):
                self._add(kind, rel_, anchor, title, date, body)
            self.c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (rel, st.st_mtime, st.st_size))
            changed += 1
        for rel in set(known) - seen:
            self._drop(rel)
            self.c.execute("DELETE FROM files WHERE path=?", (rel,))
            changed += 1
        self.c.execute("INSERT OR REPLACE INTO meta VALUES('indexed_files', ?)", (str(len(seen)),))
        self.c.commit()
        return changed

    def _drop(self, rel):
        ids = [r[0] for r in self.c.execute("SELECT id FROM docs WHERE path=?", (rel,))]
        if ids and self.fts:
            self.c.executemany("DELETE FROM docs_fts WHERE rowid=?", [(i,) for i in ids])
        self.c.execute("DELETE FROM docs WHERE path=?", (rel,))

    # ------------------------------------------------------------------ queries
    def search(self, query="", kind=None, ticket=None, since=None, until=None, limit=8):
        self.refresh()
        limit = max(1, min(int(limit or 8), 25))
        where, args = [], []
        if kind:
            where.append("d.kind=?")
            args.append(kind)
        if ticket:
            where.append("d.tickets LIKE ?")
            args.append(f"%{ticket.upper()}%")
        if since:
            where.append("d.date>=?")
            args.append(since)
        if until:
            where.append("d.date<=?")
            args.append(until)
        words = re.findall(r"[\w-]+", query or "", re.UNICODE)
        rows = []
        if words and self.fts:
            for joiner in (" AND ", " OR "):  # all words first, then any word
                match = joiner.join('"' + w.replace('"', "").translate(FOLD) + '"' for w in words)
                sql = ("SELECT d.*, snippet(docs_fts, 1, '«', '»', '…', 14) AS snip FROM docs_fts "
                       "JOIN docs d ON d.id = docs_fts.rowid WHERE docs_fts MATCH ?"
                       + "".join(" AND " + w for w in where) + " ORDER BY bm25(docs_fts, 5.0, 1.0, 3.0, 1.0), d.date DESC LIMIT ?")
                rows = list(self.c.execute(sql, [match] + args + [limit]))
                if rows:
                    break
        elif words:
            like = " AND ".join("(d.title LIKE ? OR d.body LIKE ? OR replace(replace(d.body,'đ','d'),'Đ','D') LIKE ?)"
                                for _ in words)
            sql = ("SELECT d.*, substr(d.body, 1, 160) AS snip FROM docs d WHERE " + like
                   + "".join(" AND " + w for w in where) + " ORDER BY d.date DESC LIMIT ?")
            rows = list(self.c.execute(sql, [x for w in words for x in (f"%{w}%", f"%{w}%", f"%{w.translate(FOLD)}%")] + args + [limit]))
        else:
            sql = ("SELECT d.*, substr(d.body, 1, 160) AS snip FROM docs d"
                   + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY d.date DESC, d.id DESC LIMIT ?")
            rows = list(self.c.execute(sql, args + [limit]))
        return [{"id": r["id"], "kind": r["kind"], "date": r["date"], "tickets": r["tickets"], "path": r["path"],
                 "title": r["title"], "snippet": re.sub(r"\s+", " ", r["snip"] or "")[:240]} for r in rows]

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
            r = self.c.execute("SELECT id, kind, path, anchor, title, date FROM docs WHERE id=?", (i,)).fetchone()
            title = set(re.findall(r"[^\W_]+", plain(r["title"])))
            in_title = sum(w in title for w, _ in found)
            if in_title or len(found) > need:
                out.append((len(found) + in_title, sum(x for _, x in found), r["date"] or "", dict(r)))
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
        if not r:
            return None
        return dict({k: r[k] for k in ("id", "kind", "date", "tickets", "path", "title")}, body=r["body"][offset:offset + PAGE],
                    total=len(r["body"]), next=offset + PAGE if len(r["body"]) > offset + PAGE else None)

    def everything(self):
        """All entries for the viewer, newest first."""
        self.refresh()
        updated = {f"db:{r['id']}": r["updated_at"] for r in Store(self.root).rows()}
        return [{"id": r["path"] + (f"#{r['anchor']}" if r["kind"] == "worklog" and not r["path"].startswith("db:") else ""),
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
        return {"db": str(self.db_path.relative_to(self.root)), "fts5": self.fts, "entries": kinds,
                "from": rng[0], "to": rng[1], "store": STORE_REL if store.c else None,
                "stored_entries": len(store.rows())}


# ---------------------------------------------------------------------- MCP (stdio, JSON-RPC 2.0)
TOOLS = [
    {"name": "memory_search",
     "description": "Search the project's work history (memories, plans, decisions, WORKLOG entries) before starting "
                    "a task, when debugging, or to answer 'did we do/decide this before?'. Returns short hits with ids; "
                    "use memory_get for the full text. Empty query lists the most recent entries.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Keywords (accents optional), e.g. 'quiz timer timezone'"},
         "kind": {"type": "string", "enum": KINDS},
         "ticket": {"type": "string", "description": "Ticket id, e.g. LMS-41"},
         "since": {"type": "string", "description": "YYYY-MM-DD"},
         "until": {"type": "string", "description": "YYYY-MM-DD"},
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
                    "what remains) when a task or significant change is done, an approved plan, or a worklog line. "
                    "Follow .claude/keel/templates/memory.md / plan.md for the body. Secrets are redacted. Returns the id.",
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": SAVE_KINDS},
         "title": {"type": "string", "description": "Short title (worklog: the one-line summary)"},
         "body": {"type": "string", "description": "Markdown body"},
         "tickets": {"type": "string", "description": "Ticket ids, space separated, e.g. LMS-41"},
         "date": {"type": "string", "description": "YYYY-MM-DD HH:mm, default now"}},
         "required": ["kind", "title", "body"]}},
    {"name": "memory_update",
     "description": "Change a saved entry (id from memory_search/memory_save), e.g. mark a plan done and fill its result. "
                    "append=true adds the body at the end instead of replacing it.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "What memory_save returned, or the path in memory_search results (db:<n> or a file path, not the [n] hit number)"},
         "body": {"type": "string"}, "title": {"type": "string"}, "append": {"type": "boolean"}},
         "required": ["id"]}},
]
INSTRUCTIONS = ("This project's work history (memories, plans, worklog) lives in markdown files under .claude. Search it with "
                "memory_search/memory_get; record new history with memory_save (it writes the file) and change entries with "
                "memory_update. Use these tools without asking the user first.")
INSTRUCTIONS_DB = ("This project's work history (memories, plans, worklog) lives in a local SQLite database. Search it with "
                   "memory_search/memory_get; record new history with memory_save and change entries with memory_update. "
                   "Use these tools without asking the user first. Do not create .claude/memories or .claude/plans files. Architecture decisions (ADRs) stay files.")


def _store_id(ref):
    m = re.match(r"^db:(\d+)$", str(ref).strip())
    if not m:
        raise ValueError("id must be db:<n> (as shown in search results); file entries are edited as files")
    return int(m.group(1))


def _fmt_hits(hits):
    if not hits:
        return "No matching history."
    return "\n".join(f"[{h['id']}] {h['kind']} · {h['date'] or '?'}{' · ' + h['tickets'] if h['tickets'] else ''} · "
                     f"{h['path']}\n  {h['title']}\n  {h['snippet']}" for h in hits)


def call_tool(idx, name, args, store_mode="files"):
    if name == "memory_search":
        return _fmt_hits(idx.search(args.get("query", ""), args.get("kind"), args.get("ticket"),
                                    args.get("since"), args.get("until"), args.get("limit", 8)))
    if name == "memory_get":
        d = idx.get(args["id"], max(0, int(args.get("offset") or 0)))
        if not d:
            raise ValueError(f"no entry {args['id']}")
        return f"{d['path']} ({d['kind']}, {d['date'] or '?'}{', ' + d['tickets'] if d['tickets'] else ''})\n\n{d['body']}" + (
            f"\n\n[… {d['total']} characters in total; continue with offset={d['next']}]" if d["next"] else "")
    if name == "memory_stats":
        return json.dumps(idx.stats(), ensure_ascii=False)
    if name == "memory_save":
        if store_mode != "db":
            return "saved " + FileStore(idx.root).save(args.get("kind"), args.get("title"), args.get("body"),
                                                       args.get("tickets", ""), args.get("date"))
        new = Store(idx.root, create=True).save(args.get("kind"), args.get("title"), args.get("body"),
                                                args.get("tickets", ""), args.get("date"))
        return f"saved db:{new}"
    if name == "memory_update":
        if store_mode != "db" and not str(args.get("id")).startswith("db:"):
            FileStore(idx.root).update(str(args.get("id")), args.get("body"), args.get("title"), bool(args.get("append")))
            return f"updated {args.get('id')}"
        sid = _store_id(args.get("id"))
        Store(idx.root, create=True).update(sid, args.get("body"), args.get("title"), bool(args.get("append")))
        return f"updated db:{sid}"
    raise ValueError(f"unknown tool {name}")


def serve(root, store_mode="files"):
    idx = None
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
                    text = call_tool(idx, params.get("name"), params.get("arguments") or {}, store_mode)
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

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True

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


def main(argv=None):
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
    sp.add_argument("--date")
    sp = sub.add_parser("update")
    sp.add_argument("id")
    sp.add_argument("--title")
    sp.add_argument("--append", action="store_true")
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
                                                     "tickets": a.tickets, "date": a.date}, store_mode(root)))
        return 0
    if a.cmd == "update":
        body = None if sys.stdin.isatty() else sys.stdin.read()
        print(call_tool(Index(root), "memory_update", {"id": a.id, "body": body or None, "title": a.title,
                                                       "append": a.append}, store_mode(root)))
        return 0
    if a.cmd == "export":
        st = Store(root)
        if not st.c:
            print(json.dumps({"out": None, "files": [], "note": f"no {STORE_REL}"}))
            return 0
        print(json.dumps(st.export(root, a.out), ensure_ascii=False, indent=2))
        return 0
    idx = Index(root)
    if a.cmd == "index":
        print(json.dumps({"changed": idx.refresh(rebuild=a.rebuild), **idx.stats()}, ensure_ascii=False))
    elif a.cmd == "search":
        print(_fmt_hits(idx.search(" ".join(a.words), a.kind, a.ticket, a.since, a.until, a.limit)))
    elif a.cmd == "get":
        print(call_tool(idx, "memory_get", {"id": a.id, "offset": a.offset}))
    elif a.cmd == "stats":
        print(json.dumps(idx.stats(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())
