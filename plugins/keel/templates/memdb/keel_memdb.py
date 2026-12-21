#!/usr/bin/env python3
"""keel-memory: SQLite (FTS5) search index over the project's work history, served as a local MCP server (stdio).

Files stay the source of truth - .claude/memories, .claude/plans, .claude/decisions and .claude/WORKLOG.md
(one entry per "## " heading). The index lives in .claude/.cache/keel/memory.db (gitignored, rebuildable) and is
refreshed incrementally on every call, so nothing has to remember to "save to the database".

Usage:
  keel_memdb.py serve                     MCP server on stdin/stdout (used by .mcp.json)
  keel_memdb.py index [--rebuild]         refresh the index
  keel_memdb.py search <words> [--kind K] [--ticket T] [--since YYYY-MM-DD] [--limit N]
  keel_memdb.py get <id>
  keel_memdb.py stats
Python 3.8+ stdlib only. Secrets that look like tokens/keys are redacted before indexing.
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

VERSION = "1.1.0"
# FTS5 strips accents but "đ" is its own letter, so "diem" would never find "điểm": fold it ourselves
FOLD = str.maketrans("đĐ", "dD")
SOURCES = [("memory", "memories"), ("plan", "plans"), ("decision", "decisions")]
KINDS = ["memory", "plan", "decision", "worklog"]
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
    return Path(__file__).resolve().parents[2]  # <root>/.claude/memdb/keel_memdb.py


def redact(text):
    for r in SECRET_RES:
        text = r.sub("[REDACTED]", text)
    return text


class Index:
    def __init__(self, root):
        self.root = Path(root)
        self.claude = self.root / ".claude"
        db = self.claude / ".cache" / "keel" / "memory.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db
        self.c = sqlite3.connect(str(db))
        self.c.row_factory = sqlite3.Row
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

    @staticmethod
    def _date(*texts):
        for t in texts:
            m = DATE_RE.search(t or "")
            if m:
                return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return None

    def _entries(self, path, kind, text):
        rel = path.relative_to(self.root).as_posix()
        if kind == "worklog":
            parts = re.split(r"(?m)^(?=## )", text)
            for i, part in enumerate(p for p in parts if p.startswith("## ")):
                head = part.splitlines()[0][3:].strip()
                yield rel, i, head, self._date(head), part
            return
        title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), path.stem)
        fm = re.match(r"^---\n(.*?)\n---", text, re.S)
        if fm:
            t = re.search(r"(?m)^(title|name):\s*(.+)$", fm.group(1))
            title = t.group(2).strip() if t else title
        yield rel, 0, title, self._date(path.name, text[:400]), text

    def refresh(self, rebuild=False):
        if rebuild:
            self.c.executescript("DELETE FROM files; DELETE FROM docs;" + (" DELETE FROM docs_fts;" if self.fts else ""))
        wanted = self._wanted()
        known = {r["path"]: (r["mtime"], r["size"]) for r in self.c.execute("SELECT * FROM files")}
        seen, changed = set(), 0
        for p, kind in wanted.items():
            rel = p.relative_to(self.root).as_posix()
            seen.add(rel)
            st = p.stat()
            if known.get(rel) == (st.st_mtime, st.st_size) or st.st_size > MAX_BODY:
                continue
            self._drop(rel)
            text = redact(p.read_text(encoding="utf-8", errors="replace"))
            for rel_, anchor, title, date, body in self._entries(p, kind, text):
                tickets = " ".join(dict.fromkeys(TICKET_RE.findall(title + "\n" + body)))
                cur = self.c.execute("INSERT INTO docs(kind,path,anchor,title,date,tickets,body) VALUES(?,?,?,?,?,?,?)",
                                     (kind, rel_, anchor, title, date, tickets, body))
                if self.fts:
                    self.c.execute("INSERT INTO docs_fts(rowid,title,body,tickets,fold) VALUES(?,?,?,?,?)",
                                   (cur.lastrowid, title, body, tickets, (title + "\n" + body).translate(FOLD)))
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

    def get(self, doc_id):
        self.refresh()
        r = self.c.execute("SELECT * FROM docs WHERE id=?", (int(doc_id),)).fetchone()
        if not r:
            return None
        return dict({k: r[k] for k in ("id", "kind", "date", "tickets", "path", "title")}, body=r["body"][:20000])

    def stats(self):
        self.refresh()
        kinds = {r[0]: r[1] for r in self.c.execute("SELECT kind, count(*) FROM docs GROUP BY kind")}
        rng = self.c.execute("SELECT min(date), max(date) FROM docs").fetchone()
        return {"db": str(self.db_path.relative_to(self.root)), "fts5": self.fts, "entries": kinds,
                "from": rng[0], "to": rng[1]}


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
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "memory_stats", "description": "Size and date range of the indexed work history.",
     "inputSchema": {"type": "object", "properties": {}}},
]
INSTRUCTIONS = ("Read-only search over this project's .claude history files. To add history, write the files "
                "(.claude/memories, .claude/plans, .claude/WORKLOG.md) as the project rules say; they are indexed automatically.")


def _fmt_hits(hits):
    if not hits:
        return "No matching history."
    return "\n".join(f"[{h['id']}] {h['kind']} · {h['date'] or '?'}{' · ' + h['tickets'] if h['tickets'] else ''} · "
                     f"{h['path']}\n  {h['title']}\n  {h['snippet']}" for h in hits)


def call_tool(idx, name, args):
    if name == "memory_search":
        return _fmt_hits(idx.search(args.get("query", ""), args.get("kind"), args.get("ticket"),
                                    args.get("since"), args.get("until"), args.get("limit", 8)))
    if name == "memory_get":
        d = idx.get(args["id"])
        if not d:
            raise ValueError(f"no entry {args['id']}")
        return f"{d['path']} ({d['kind']}, {d['date'] or '?'}{', ' + d['tickets'] if d['tickets'] else ''})\n\n{d['body']}"
    if name == "memory_stats":
        return json.dumps(idx.stats(), ensure_ascii=False)
    raise ValueError(f"unknown tool {name}")


def serve(root):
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
                          "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                idx = idx or Index(root)
                try:
                    text = call_tool(idx, params.get("name"), params.get("arguments") or {})
                    result = {"content": [{"type": "text", "text": text}], "isError": False}
                except (ValueError, KeyError, sqlite3.Error) as e:
                    result = {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
                continue
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:  # never crash the server
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}})


def main(argv=None):
    p = argparse.ArgumentParser(prog="keel_memdb")
    p.add_argument("--project")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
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
    sp.add_argument("id", type=int)
    sub.add_parser("stats")
    a = p.parse_args(argv)
    root = Path(a.project) if a.project else project_root()
    if a.cmd == "serve":
        return serve(root)
    idx = Index(root)
    if a.cmd == "index":
        print(json.dumps({"changed": idx.refresh(rebuild=a.rebuild), **idx.stats()}, ensure_ascii=False))
    elif a.cmd == "search":
        print(_fmt_hits(idx.search(" ".join(a.words), a.kind, a.ticket, a.since, a.until, a.limit)))
    elif a.cmd == "get":
        print(call_tool(idx, "memory_get", {"id": a.id}))
    elif a.cmd == "stats":
        print(json.dumps(idx.stats(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())
