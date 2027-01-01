#!/usr/bin/env python3
"""keel-memory for a team: the history databases of several people, kept the same through one PostgreSQL table.

Everybody still reads and writes .claude/data/history.db on their own machine, so search stays fast and work goes on without a
network. This module sends new and changed entries to the table and fetches those of the others.

  keel_team.py init [--install]      connect this machine: creates the table if needed, then fetches what the team has
  keel_team.py status                connection, what was sent and fetched, the last problem
  keel_team.py sync                  now, instead of in the background
  keel_team.py push-existing [--yes] entries from before `init` stay private until this is run; without --yes it only lists them
  keel_team.py withdraw ID           take one entry (db:12) back from the team; your own copy stays

The connection is KEEL_TEAM_DB in `env` of .claude/settings.local.json, a JSON value:
  {"host": "db.example.com", "port": 5432, "database": "history", "user": "sam", "password": "...", "project": "shop"}
Also possible: schema, author, sslmode, sslrootcert, or "url" in place of host to password. The password is never printed.
"""
import argparse
import importlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "hooks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
import keel_memdb as db  # noqa: E402

NAME = "KEEL_TEAM_DB"
FIELDS = ("host", "port", "database", "user", "password", "url", "schema", "project", "author", "sslmode", "sslrootcert")
DRIVER = "psycopg[binary]==3.3.11" if sys.version_info >= (3, 10) else "psycopg[binary]==3.2.13"
EXAMPLE = '{"host": "db.example.com", "port": 5432, "database": "history", "user": "sam", "password": "...", "project": "shop"}'
SHARED = ("kind", "title", "date", "tickets", "body")
BATCH = 200
PRIVATE = -1  # version of an entry that was withdrawn: never sent again


class TeamError(Exception):
    """A problem with a message for people."""


# ---------------------------------------------------------------------- settings and driver
def settings(root):
    """The connection as a dict, or None when nothing is configured."""
    import settings_env
    path = Path(root) / ".claude/settings.local.json"
    try:
        whole = next((w for n, w, _ in settings_env.load(str(path)) if n == NAME), None)
    except OSError:
        return None
    except ValueError:
        raise TeamError(".claude/settings.local.json is not valid JSON")
    if not whole:
        return None
    try:
        c = json.loads(whole)
    except ValueError:
        c = None
    if not isinstance(c, dict):
        raise TeamError(f"{NAME} must be a JSON value like {EXAMPLE}")
    unknown = sorted(set(c) - set(FIELDS))
    if unknown:
        raise TeamError(f"{NAME}: unknown field {', '.join(unknown)}. Known: {', '.join(FIELDS)}")
    missing = [f for f in ("host", "database", "user") if not c.get(f)] if not c.get("url") else []
    if missing:
        raise TeamError(f"{NAME}: {', '.join(missing)} missing")
    c = {k: str(v) for k, v in c.items() if v not in (None, "")}
    c.setdefault("project", Path(root).resolve().name)
    c.setdefault("author", _author(root))
    return c


def _author(root):
    try:
        r = subprocess.run(["git", "-C", str(root), "config", "user.name"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
        name = r.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    return name or os.environ.get("USER") or os.environ.get("USERNAME") or "someone"


def driver_dir(root):
    return Path(root) / ".claude/.cache/keel" / ("team-py%d.%d" % sys.version_info[:2])


def driver(root):
    """The psycopg module: the one of the system, or the private one below .claude/.cache/keel/. None when there is none."""
    own = str(driver_dir(root))
    if os.path.isdir(own) and own not in sys.path:
        sys.path.append(own)
        importlib.invalidate_caches()
    try:
        import psycopg
        return psycopg
    except ImportError:
        return None


def install_driver(root):
    import shutil
    target = str(driver_dir(root))
    pip = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--only-binary", ":all:", "--target", target, DRIVER]
    uv = shutil.which("uv")
    tried = ""
    for cmd in [pip] + ([[uv, "pip", "install", "--quiet", "--only-binary", ":all:", "--python", sys.executable, "--target", target, DRIVER]] if uv else []):
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
        if r.returncode == 0 and driver(root):
            return
        tried = r.stdout.decode("utf-8", "replace").strip()[-400:]
    raise TeamError(f"could not install {DRIVER}: {tried}\nInstall pip or uv and try again, or install psycopg 3 for the whole system "
                    "(Debian and Ubuntu: sudo apt install python3-psycopg)")


def clean(text, conf):
    """An error message without the password, in case the server or the driver repeats it."""
    text = re.sub(r"(://[^:/@\s]*:)[^@\s]+@", r"\1***@", str(text).strip())
    return text.replace(conf["password"], "***") if (conf or {}).get("password") else text


def connect(root, conf):
    pg = driver(root)
    if not pg:
        raise TeamError("the PostgreSQL driver is missing; run keel_team.py init --install")
    args = {"connect_timeout": 5, "application_name": "keel-memory", "keepalives_idle": 10, "tcp_user_timeout": 10000}
    for field, arg in (("host", "host"), ("port", "port"), ("database", "dbname"), ("user", "user"), ("password", "password"),
                       ("sslmode", "sslmode"), ("sslrootcert", "sslrootcert")):
        if field in conf:
            args[arg] = conf[field]
    if "sslmode" not in conf and "sslmode=" not in conf.get("url", ""):
        args["sslmode"] = "require"  # never fall back to a connection that others can read
    try:
        return pg.connect(conf.get("url", ""), prepare_threshold=None, **args)
    except pg.Error as e:
        raise TeamError("cannot connect: " + clean(e, conf)) from None


# ---------------------------------------------------------------------- local side
class Local:
    """What this machine knows about the team, in two extra tables of history.db."""

    def __init__(self, root, create=False):
        self.c = db.Store(root, create=create).c  # without create this only reads: most projects share nothing
        self.ready = create or self.c is not None and bool(self.c.execute("SELECT 1 FROM sqlite_master WHERE name='team_state'").fetchone())
        if self.ready:
            self.c.isolation_level = None  # transactions are written out below
            self.c.execute("CREATE TABLE IF NOT EXISTS team_state(key TEXT PRIMARY KEY, value TEXT)")
            self.c.execute("CREATE TABLE IF NOT EXISTS team_map(id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, version INTEGER NOT NULL,"
                           " base TEXT, author TEXT)")

    def get(self, key, default=None):
        r = self.c.execute("SELECT value FROM team_state WHERE key=?", (key,)).fetchone() if self.ready else None
        return r[0] if r else default

    def set(self, key, value):
        self.c.execute("INSERT OR REPLACE INTO team_state VALUES(?,?)", (key, None if value is None else str(value)))

    def waiting(self):
        """Ids of the entries to send: changed since the last exchange, or new since `init`. Imported files count as old."""
        rows = self.c.execute("SELECT e.*, m.uid, m.version, m.base FROM entries e LEFT JOIN team_map m ON m.id = e.id ORDER BY e.id").fetchall()
        first = int(self.get("first_id", 0))
        return [r["id"] for r in rows if (r["version"] != PRIVATE and pack(r) != r["base"] if r["uid"] else r["id"] >= first and not r["source"])]

    def private(self):
        """Entries nobody else has: from before `init`, or imported from files."""
        return self.c.execute("SELECT * FROM entries WHERE id NOT IN (SELECT id FROM team_map) AND (id < ? OR source IS NOT NULL) ORDER BY id",
                              (int(self.get("first_id", 0)),)).fetchall()

    def adopt(self, entry_id):
        """Give an entry its shared id. Two sessions at once get the same one."""
        self.c.execute("INSERT OR IGNORE INTO team_map(id, uid, version) VALUES(?,?,0)", (entry_id, str(uuid.uuid4())))


def pack(r):
    return json.dumps([r[f] or "" for f in SHARED], ensure_ascii=False)


def merge(base, mine, theirs, me, when):
    """Two people changed one entry. Every text survives; what only one side changed is taken from that side."""
    base = base or {f: "" for f in SHARED}
    out = {f: theirs[f] if mine[f] == base[f] else mine[f] if theirs[f] == base[f] else theirs[f] for f in SHARED}
    if "memory" in (mine["kind"], theirs["kind"]) and base["kind"] == "backlog":  # finished by one of them
        done = mine if mine["kind"] == "memory" else theirs
        out.update(kind="memory", date=done["date"])
    out["tickets"] = " ".join(dict.fromkeys(f"{theirs['tickets']} {mine['tickets']}".split()))
    a, b, old = theirs["body"], mine["body"], base["body"].rstrip()
    if b not in (a, base["body"]) and a != base["body"]:
        if old and a.startswith(old) and b.startswith(old):  # both only added something
            out["body"] = a.rstrip() + "\n\n" + b[len(old):].strip() + "\n"
        else:
            title = f", titled \"{mine['title']}\"" if mine["title"] not in (theirs["title"], base["title"]) else ""
            out["body"] = f"{a.rstrip()}\n\n## The version of {me}, changed at the same time ({when}){title}\n\n{b.strip()}\n"
    return out


# ---------------------------------------------------------------------- exchange
class Team:
    def __init__(self, root):
        self.root, self.conf = Path(root), settings(root)
        if not self.conf:
            raise TeamError(f"{NAME} is not set in `env` of .claude/settings.local.json. Example: \"{NAME}\": {EXAMPLE}")
        self.project = self.conf["project"]

    def __enter__(self):
        self.pg = connect(self.root, self.conf)
        from psycopg import sql
        self.table = sql.Identifier(*([self.conf["schema"]] if "schema" in self.conf else []), "keel_entries")
        self.sql = lambda text: sql.SQL(text).format(t=self.table)
        return self

    def __exit__(self, *_):
        self.pg.close()

    def begin(self, lock=False):
        """A transaction that cannot hang. With lock, writers of one project take turns: the numbers in `seq` then become visible in
        their order, and nobody who reads "everything after 41" can miss 42."""
        import contextlib

        @contextlib.contextmanager
        def block():
            with self.pg.transaction():
                self.pg.execute("SET LOCAL statement_timeout = 15000")
                self.pg.execute("SET LOCAL lock_timeout = 5000")
                if lock:
                    self.pg.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("keel:" + self.project,))
                yield
        return block()

    def create(self):
        with self.begin():
            name = f"{self.conf['schema']}.keel_entries" if "schema" in self.conf else "keel_entries"
            if self.pg.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0]:
                return False
            self.pg.execute(self.sql("CREATE TABLE {t} (uid uuid PRIMARY KEY, project text NOT NULL, seq bigint NOT NULL, version integer NOT NULL,"
                                     " kind text NOT NULL, title text NOT NULL, date text, tickets text, body text NOT NULL, author text,"
                                     " created_at double precision, updated_at double precision, deleted boolean NOT NULL DEFAULT false,"
                                     " UNIQUE (project, seq))"))
            return True

    def projects(self):
        with self.begin():
            return dict(self.pg.execute(self.sql("SELECT project, count(*) FROM {t} WHERE NOT deleted GROUP BY project ORDER BY project")).fetchall())

    def pull(self, local):
        """Fetch what others changed. Returns (new, changed, merged)."""
        new = changed = merged = 0
        while True:
            after = int(local.get("seq", 0))
            with self.begin():
                rows = self.pg.execute(self.sql("SELECT seq, uid::text, version, author, created_at, updated_at, deleted, kind, title, date, tickets, body"
                                                " FROM {t} WHERE project = %s AND seq > %s ORDER BY seq LIMIT %s"), (self.project, after, BATCH)).fetchall()
            if not rows:
                return new, changed, merged
            local.c.execute("BEGIN IMMEDIATE")
            try:
                if int(local.get("seq", 0)) == after:  # otherwise another session was faster
                    for row in rows:
                        what = self.take(local, *row[:7], dict(zip(SHARED, (x or "" for x in row[7:]))))
                        new, changed, merged = new + (what == "new"), changed + (what == "changed"), merged + (what == "merged")
                    local.set("seq", rows[-1][0])
                local.c.execute("COMMIT")
            except BaseException:
                local.c.execute("ROLLBACK")
                raise

    def take(self, local, seq, uid, version, author, created, updated, deleted, theirs):
        c, m = local.c, local.c.execute("SELECT * FROM team_map WHERE uid=?", (uid,)).fetchone()
        mine = c.execute("SELECT * FROM entries WHERE id=?", (m["id"],)).fetchone() if m else None
        if deleted:
            if m and m["version"] != PRIVATE:
                if mine and m["version"] and pack(mine) == m["base"] and m["author"] != self.conf["author"]:
                    c.execute("DELETE FROM entries WHERE id=?", (m["id"],))
                c.execute("UPDATE team_map SET version=? WHERE uid=?", (PRIVATE, uid))
            return None
        if not m:
            at = c.execute("INSERT INTO entries(kind,title,date,tickets,body,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                           (*(theirs[f] for f in SHARED), created, updated)).lastrowid
            c.execute("INSERT INTO team_map(id,uid,version,base,author) VALUES(?,?,?,?,?)", (at, uid, version, pack(theirs), author))
            return "new"
        if m["version"] == PRIVATE or version <= m["version"] or not mine:
            return None
        base = dict(zip(SHARED, json.loads(m["base"]))) if m["base"] else None
        own, what = {f: mine[f] or "" for f in SHARED}, "changed"
        if own != (base or theirs):
            theirs_raw, theirs, what, updated = theirs, merge(base, own, theirs, self.conf["author"], time.strftime("%Y-%m-%d %H:%M")), "merged", time.time()
        else:
            theirs_raw = theirs
        if theirs != own:
            c.execute("UPDATE entries SET kind=?, title=?, date=?, tickets=?, body=?, updated_at=? WHERE id=?",
                      (*(theirs[f] for f in SHARED), updated, m["id"]))
        c.execute("UPDATE team_map SET version=?, base=?, author=coalesce(author, ?) WHERE id=?", (version, pack(theirs_raw), author, m["id"]))
        return what if theirs != own else None

    def push(self, local, ids):
        """Send entries. Returns (sent, whether someone else was faster with one of them)."""
        sent, behind = 0, False
        for i in ids:
            local.adopt(i)
            r = local.c.execute("SELECT e.*, m.uid, m.version, m.base FROM entries e JOIN team_map m ON m.id = e.id WHERE e.id=?", (i,)).fetchone()
            if not r or r["version"] == PRIVATE or pack(r) == r["base"]:
                continue
            values = [r["kind"]] + [db.redact(r[f] or "").replace("\0", "") for f in SHARED[1:]]
            with self.begin(lock=True):
                seq = self.pg.execute(self.sql("SELECT coalesce(max(seq), 0) + 1 FROM {t} WHERE project = %s"), (self.project,)).fetchone()[0]
                if r["version"]:
                    q = self.pg.execute(self.sql("UPDATE {t} SET seq=%s, version=version+1, kind=%s, title=%s, date=%s, tickets=%s, body=%s, updated_at=%s"
                                                 " WHERE uid=%s AND version=%s AND NOT deleted"), (seq, *values, r["updated_at"], r["uid"], r["version"]))
                else:  # the same entry twice (two sessions, or an answer that got lost) is stored once
                    q = self.pg.execute(self.sql("INSERT INTO {t}(uid, project, seq, version, kind, title, date, tickets, body, author, created_at, updated_at)"
                                                 " VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (uid) DO NOTHING"),
                                        (r["uid"], self.project, seq, *values, self.conf["author"], r["created_at"], r["updated_at"]))
                done = q.rowcount == 1
            if done:
                local.c.execute("UPDATE team_map SET version=?, base=?, author=coalesce(author, ?) WHERE id=? AND version=?",
                                (r["version"] + 1, pack(r), self.conf["author"], i, r["version"]))
            sent, behind = sent + done, behind or not done
        return sent, behind

    def sync(self, local):
        total = {"fetched": 0, "changed": 0, "merged": 0, "sent": 0}
        for _ in range(5):
            for k, n in zip(("fetched", "changed", "merged"), self.pull(local)):
                total[k] += n
            sent, behind = self.push(local, local.waiting())
            total["sent"] += sent
            if not behind:
                break
        return total

    def withdraw(self, local, entry_id):
        m = local.c.execute("SELECT * FROM team_map WHERE id=?", (entry_id,)).fetchone()
        if not m or m["version"] < 1:
            raise TeamError(f"db:{entry_id} is not shared")
        with self.begin(lock=True):
            self.pg.execute(self.sql("UPDATE {t} SET deleted=true, version=version+1, title='', body='', tickets='', updated_at=%s,"
                                     " seq=(SELECT max(seq)+1 FROM {t} WHERE project=%s) WHERE uid=%s"), (time.time(), self.project, m["uid"]))
        local.c.execute("UPDATE team_map SET version=? WHERE id=?", (PRIVATE, entry_id))


def same_place(local, conf):
    """`seq` and the versions belong to one project in one database: after a change of either, nothing may be sent by guess."""
    here = json.dumps([conf.get("url") and re.sub(r"//[^@/]*@", "//", conf["url"]) or [conf.get("host"), conf.get("port", "5432"), conf.get("database")],
                       conf.get("schema"), conf["project"]])
    return local.get("place") in (None, here), here


def sync_now(root):
    """One exchange; the outcome is kept for `status`. Raises TeamError."""
    local, conf = Local(root), None
    if not local.ready:
        raise TeamError("this machine is not connected yet; run keel_team.py init")
    try:
        team = Team(root)
        conf = team.conf
        if not same_place(local, conf)[0]:
            raise TeamError(f"{NAME} now points to another database or project; run keel_team.py init")
        with team:
            try:
                got = team.sync(local)
            except driver(root).Error as e:
                raise TeamError(clean(e, conf)) from None
    except TeamError as e:
        local.set("error", f"{time.strftime('%Y-%m-%d %H:%M')} {e}")
        local.set("failing_since", local.get("failing_since") or time.time())
        raise
    local.set("error", None)
    local.set("failing_since", None)
    local.set("synced", time.time())
    return got


class Background:
    """Exchanges beside the MCP server. A slow or missing network never holds up an answer for more than WAIT seconds."""
    EVERY, WAIT, PAUSE = 60, 3, 300

    def __init__(self, root):
        self.root, self.thread, self.again, self.not_before, self.lock = root, None, False, 0.0, threading.Lock()

    def age(self):
        """Seconds since the last exchange, of any session; None when this project does not share its history."""
        try:
            local = Local(self.root)
            return time.time() - float(local.get("synced", 0)) if local.ready and settings(self.root) else None
        except (TeamError, db.sqlite3.Error, OSError, ValueError):
            return None

    def start(self, wait=0.0):
        with self.lock:
            self.again = True
            if not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self.work, daemon=True)
                self.thread.start()
            t = self.thread
        if wait:
            t.join(wait)

    def work(self):
        while True:
            with self.lock:
                if not self.again:
                    self.thread = None
                    return
                self.again = False
            try:
                sync_now(self.root)
            except Exception:  # offline, wrong password...: kept for `status`, sent next time
                self.not_before = time.time() + self.PAUSE

    def before_search(self):
        if time.time() >= self.not_before and (self.age() or 0) > self.EVERY:
            self.start(self.WAIT)

    def after_save(self, wait=0.0):
        if self.age() is not None:
            self.start(wait)


# ---------------------------------------------------------------------- command line
def init(root, install):
    conf = settings(root)
    if not conf:
        raise TeamError(f"first put this into `env` of .claude/settings.local.json (never into the chat), with your own values:\n  \"{NAME}\": {EXAMPLE}")
    if not driver(root):
        if not install:
            raise TeamError(f"this needs {DRIVER}. `init --install` puts it into {driver_dir(root).relative_to(root).as_posix()}/, nowhere else")
        install_driver(root)
    with Team(root) as team:
        try:
            made = team.create()
            there = team.projects()
        except driver(root).Error as e:
            raise TeamError(clean(e, conf)) from None
    local = Local(root, create=True)
    same, here = same_place(local, conf)
    local.c.execute("BEGIN IMMEDIATE")
    if not same:  # another database: what was shared there is private here until push-existing
        local.c.execute("DELETE FROM team_map")
        local.set("seq", 0)
    if not same or local.get("first_id") is None:
        local.set("first_id", local.c.execute("SELECT coalesce(max(id), 0) + 1 FROM entries").fetchone()[0])
    local.set("place", here)
    local.c.execute("COMMIT")
    print(f"Connected as {conf['author']}, project \"{conf['project']}\"" + (", table keel_entries created" if made else "") + ".")
    if conf["project"] not in there and there:
        print("Nobody shares a project of this name yet. The database has: " + ", ".join(there) + ". Everybody must use the same \"project\".")
    report(sync_now(root))
    old = len(local.private())
    if old:
        print(f"{old} earlier entries stay on this machine only. `push-existing` shows them and can share them.")


def report(got):
    print("Fetched {fetched} new and {changed} changed, sent {sent}".format(**got) + (f", merged {got['merged']} changed on both sides" if got["merged"] else "") + ".")


def status(root):
    conf, local = settings(root), Local(root)
    if not conf:
        print(f"Not set up: {NAME} is missing in `env` of .claude/settings.local.json.")
        return
    mode = conf.get("sslmode") or (re.search(r"sslmode=([\w-]+)", conf.get("url", "")) or ["", "require"])[1]
    print(f"Project \"{conf['project']}\", author {conf['author']}, sslmode {mode}"
          + ("" if mode.startswith("verify") else " (encrypted, the server is not verified)" if mode == "require" else " (NOT safely encrypted)"))
    print("Driver: " + ("found" if driver(root) else "missing"))
    if not local.ready:
        print("This machine is not connected yet: run `init`.")
        return
    at = local.get("synced")
    print("Last exchange: " + (time.strftime("%Y-%m-%d %H:%M", time.localtime(float(at))) if at else "never"))
    print(f"Shared here: {local.c.execute('SELECT count(*) FROM team_map WHERE version > 0').fetchone()[0]}, waiting to be sent: {len(local.waiting())}, "
          f"on this machine only: {len(local.private())}")
    if local.get("error"):
        print("Last problem: " + local.get("error"))


def push_existing(root, yes):
    local = Local(root)
    if not local.ready:
        raise TeamError("this machine is not connected yet; run keel_team.py init")
    rows = local.private()
    if not rows or not yes:
        print(f"{len(rows)} entries are on this machine only." + (" Everybody with access to the database could read them:" if rows else ""))
        for r in rows[:50]:
            print(f"  db:{r['id']} {r['kind']} {r['date'] or '?'} {r['title']}")
        if len(rows) > 50:
            print(f"  ... and {len(rows) - 50} more")
        if rows:
            print("Nothing was sent. Run it again with --yes to share them all.")
        return
    for r in rows:
        local.adopt(r["id"])
    report(sync_now(root))


def main(argv=None):
    db.utf8_streams()
    p = argparse.ArgumentParser(prog="keel_team", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project-dir")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").add_argument("--install", action="store_true", help=f"install {DRIVER} below .claude/.cache/keel/")
    sub.add_parser("status")
    sub.add_parser("sync")
    sub.add_parser("push-existing").add_argument("--yes", action="store_true")
    sub.add_parser("withdraw").add_argument("id")
    a = p.parse_args(argv)
    root = Path(a.project_dir) if a.project_dir else db.project_root()
    try:
        if a.cmd == "init":
            init(root, a.install)
        elif a.cmd == "status":
            status(root)
        elif a.cmd == "sync":
            report(sync_now(root))
        elif a.cmd == "push-existing":
            push_existing(root, a.yes)
        elif a.cmd == "withdraw":
            sync_now(root)
            with Team(root) as team:
                team.withdraw(Local(root), db._store_id(a.id))
            print(f"{a.id} is no longer shared. Unchanged copies of the others go away with their next exchange. Backups of the database may still have it.")
    except (TeamError, ValueError, db.sqlite3.Error, OSError, subprocess.SubprocessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
