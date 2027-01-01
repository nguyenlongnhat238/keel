"""Sharing the history through PostgreSQL. The exchange itself needs a server:

    PW=$(openssl rand -hex 8)
    docker run -d --rm -e POSTGRES_PASSWORD=$PW -p 127.0.0.1:55432:5432 postgres:17
    KEEL_TEST_PG='{"host": "127.0.0.1", "port": 55432, "database": "postgres", "user": "postgres", "password": "'$PW'"}' python3 tools/test.py test_team

and psycopg 3 (KEEL_TEST_PG_LIB may name a folder that has it). Without them only the parts that need no server are tested.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid
from pathlib import Path

from helpers import rmtree

MEMDB = Path(__file__).resolve().parents[1] / "plugins/keel/templates/memdb"
sys.path[:0] = [str(MEMDB), str(MEMDB.parent / "hooks")] + ([os.environ["KEEL_TEST_PG_LIB"]] if os.environ.get("KEEL_TEST_PG_LIB") else [])
import keel_memdb  # noqa: E402
import keel_team  # noqa: E402

PG = json.loads(os.environ.get("KEEL_TEST_PG") or "null")


class Person:
    """One machine with its own copy of the project."""

    def __init__(self, tmp, name, conf):
        self.root, self.name = Path(tmp) / name / "shop", name
        (self.root / ".claude").mkdir(parents=True)
        self.configure(conf)

    def configure(self, conf):
        value = dict(conf, author=self.name) if isinstance(conf, dict) else conf
        (self.root / ".claude/settings.local.json").write_text(json.dumps({"env": {"KEEL_TEAM_DB": value}}), encoding="utf-8")

    def call(self, name, **args):
        return keel_memdb.call_tool(keel_memdb.Index(self.root), name, args, "db")

    def save(self, title, body="text", kind="memory", **args):
        return self.call("memory_save", kind=kind, title=title, body=body, **args).split("saved ")[1].splitlines()[0]

    def team(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = keel_team.main(["--project-dir", str(self.root), *args])
        return code, out.getvalue() + err.getvalue()

    def sync(self):
        return keel_team.sync_now(self.root)

    def entries(self):
        return {e["title"]: e["body"] for e in keel_memdb.Index(self.root).everything()}

    def ref(self, title):
        return next(e["id"] for e in keel_memdb.Index(self.root).everything() if e["title"] == title)


class OfflineTest(unittest.TestCase):
    CONF = {"host": "127.0.0.1", "port": 1, "database": "history", "user": "sam", "password": "pw-" + "never-shown-81", "project": "shop"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp, True)

    def test_settings_are_checked_without_showing_values(self):
        p = Person(self.tmp, "ann", self.CONF)
        self.assertEqual(keel_team.settings(p.root)["project"], "shop")
        for value, word in ((dict(self.CONF, pasword="x"), "pasword"), ({"host": "h", "password": self.CONF["password"]}, "database, user"), ("plain text", "JSON value")):
            p.configure(value)
            code, out = p.team("init")
            self.assertEqual(code, 1)
            self.assertIn(word, out)
            self.assertNotIn("never-shown", out)
        (p.root / ".claude/settings.local.json").write_text("{}", encoding="utf-8")
        self.assertIn("KEEL_TEAM_DB", p.team("init")[1])
        self.assertIn("Not set up", p.team("status")[1])

    def test_messages_hide_the_password(self):
        conf = {"password": self.CONF["password"]}
        out = keel_team.clean("bad: postgresql://sam:" + "other-pw" + "@h/db and " + conf["password"], conf)
        self.assertNotIn("other-pw", out)
        self.assertNotIn("never-shown", out)

    def test_a_project_without_a_team_is_left_alone(self):
        p = Person(self.tmp, "ann", self.CONF)
        p.save("Mine")
        self.assertIsNone(keel_team.Background(p.root).age())                       # configured, but init never ran
        self.assertEqual(type(keel_memdb.team_of(p.root, "files")).__name__, "_Alone")
        tables = {r[0] for r in keel_memdb.Store(p.root).c.execute("SELECT name FROM sqlite_master")}
        self.assertFalse({"team_map", "team_state"} & tables)

    def test_merge(self):
        e = dict(kind="memory", title="T", date="2026-01-01", tickets="A-1", body="base\n")
        m = lambda mine, theirs, base=e: keel_team.merge(base, dict(e, **mine), dict(e, **theirs), "ann", "today")  # noqa: E731
        self.assertEqual(m({"title": "New"}, {"body": "theirs"}), dict(e, title="New", body="theirs"))
        self.assertEqual(m({"body": "base\n\nmine"}, {"body": "base\n\ntheirs"})["body"], "base\n\ntheirs\n\nmine\n")
        both = m({"body": "mine", "title": "My title"}, {"body": "theirs", "title": "Their title"})
        self.assertEqual(both["title"], "Their title")
        for text in ("theirs", "mine", "The version of ann", "My title"):
            self.assertIn(text, both["body"])
        self.assertEqual(m({"tickets": "A-1 B-2"}, {"tickets": "A-1 C-3"})["tickets"], "A-1 C-3 B-2")
        todo = dict(e, kind="backlog")
        done = m({"kind": "memory", "date": "2026-02-02", "body": "done"}, {"kind": "backlog", "body": "base\nmore"}, todo)
        self.assertEqual((done["kind"], done["date"]), ("memory", "2026-02-02"))
        self.assertIn("more", done["body"])


@unittest.skipUnless(PG, "needs KEEL_TEST_PG")
class TeamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp, True)
        self.schema = "t" + uuid.uuid4().hex[:12]
        self.conf = dict(PG, schema=self.schema, project="shop", sslmode="disable")
        import psycopg
        self.pg = psycopg.connect(host=PG["host"], port=PG["port"], dbname=PG["database"], user=PG["user"], password=PG["password"], autocommit=True)
        self.pg.execute(f"CREATE SCHEMA {self.schema}")
        self.addCleanup(self.pg.close)
        self.addCleanup(self.pg.execute, f"DROP SCHEMA {self.schema} CASCADE")
        self.ann, self.bob = Person(self.tmp, "ann", self.conf), Person(self.tmp, "bob", self.conf)

    def join(self, *people):
        for p in people or (self.ann, self.bob):
            code, out = p.team("init")
            self.assertEqual(code, 0, out)
        return out

    def test_what_one_saves_the_other_finds(self):
        self.join()
        self.ann.save("Xuất điểm ra Excel", "Dùng openpyxl", tickets="LMS-70", keywords=["xlsx"])
        self.ann.sync()
        self.assertEqual(self.bob.sync()["fetched"], 1)
        self.assertIn("LMS-70", self.bob.call("memory_search", query="xuat diem"))
        self.bob.call("memory_update", id=self.bob.ref("Xuất điểm ra Excel"), body="Thêm csv", append=True)
        self.assertEqual(self.bob.sync()["sent"], 1)
        self.assertEqual(self.ann.sync()["changed"], 1)
        self.assertIn("Thêm csv", self.ann.entries()["Xuất điểm ra Excel"])
        for p in (self.ann, self.bob):
            self.assertEqual(p.sync(), {"fetched": 0, "changed": 0, "merged": 0, "sent": 0})

    def test_earlier_entries_stay_private_until_asked(self):
        self.ann.save("Before the team")
        out = self.join()
        self.assertIn("1 earlier", self.ann.team("init")[1])
        self.assertEqual(self.bob.entries(), {}, out)
        code, out = self.ann.team("push-existing")
        self.assertIn("Before the team", out)
        self.assertIn("Nothing was sent", out)
        self.assertEqual(self.pg.execute(f"SELECT count(*) FROM {self.schema}.keel_entries").fetchone()[0], 0)
        self.assertIn("sent 1", self.ann.team("push-existing", "--yes")[1])
        self.bob.sync()
        self.assertIn("Before the team", self.bob.entries())

    def test_imported_files_stay_private_too(self):
        self.join()
        keel_memdb.Store(self.ann.root, create=True).import_file("memory", ".claude/memories/2025-01-01-old.md", b"# Old file\n\ntext\n")
        self.assertEqual(self.ann.sync()["sent"], 0)
        self.assertIn("on this machine only: 1", self.ann.team("status")[1])

    def test_two_people_change_one_entry(self):
        self.join()
        self.ann.save("Cache", "Redis")
        self.ann.sync(), self.bob.sync()
        self.ann.call("memory_update", id=self.ann.ref("Cache"), body="Redis, one hour")
        self.bob.call("memory_update", id=self.bob.ref("Cache"), body="Memcached now")
        self.ann.sync()
        self.assertEqual(self.bob.sync()["merged"], 1)
        self.ann.sync()
        self.assertEqual(self.ann.entries(), self.bob.entries())
        for text in ("Redis, one hour", "Memcached now", "The version of bob"):
            self.assertIn(text, self.ann.entries()["Cache"])

    def test_one_finishes_what_the_other_adds_to(self):
        self.join()
        self.ann.save("Rate limit", "Need: 5 a minute", kind="backlog")
        self.ann.sync(), self.bob.sync()
        self.bob.call("memory_update", id=self.bob.ref("Rate limit"), body="Also for login", append=True)
        self.ann.call("memory_update", id=self.ann.ref("Rate limit"), done=True, body="Added a limiter")
        self.bob.sync(), self.ann.sync(), self.bob.sync()
        self.assertEqual(self.ann.entries(), self.bob.entries())
        e = keel_memdb.Index(self.bob.root).everything()[0]
        self.assertEqual(e["kind"], "memory")
        self.assertIn("Added a limiter", e["body"])
        self.assertIn("Also for login", e["body"])

    def test_many_writers_lose_nothing(self):
        people = [self.ann, self.bob, Person(self.tmp, "eve", self.conf)]
        self.join(*people)
        errors = []

        def work(p):
            try:
                for n in range(8):
                    p.save(f"{p.name} {n}")
                    p.sync()
            except Exception as e:
                errors.append(e)
        # two sessions of one person as well: they share one history.db
        threads = [threading.Thread(target=work, args=(p,)) for p in people] + [threading.Thread(target=lambda: [self.ann.sync() for _ in range(8)])]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        for p in people:
            p.sync()
            self.assertEqual(len(keel_memdb.Index(p.root).everything()), 24)
        self.assertEqual(self.pg.execute(f"SELECT count(*), count(DISTINCT seq) FROM {self.schema}.keel_entries").fetchone(), (24, 24))

    def test_someone_is_faster_between_fetching_and_sending(self):
        self.join()
        self.ann.save("Cache", "Redis")
        self.ann.sync(), self.bob.sync()
        self.ann.call("memory_update", id=self.ann.ref("Cache"), body="from ann")
        self.bob.call("memory_update", id=self.bob.ref("Cache"), body="from bob")
        pull, first = keel_team.Team.pull, [True]

        def slow(team, local):
            out = pull(team, local)
            if first and team.conf["author"] == "ann":
                first.clear()
                self.bob.sync()
            return out
        with unittest.mock.patch.object(keel_team.Team, "pull", slow):
            self.ann.sync()
        self.bob.sync()
        self.assertEqual(self.ann.entries(), self.bob.entries())
        for text in ("from ann", "from bob"):
            self.assertIn(text, self.ann.entries()["Cache"])

    def test_writers_take_turns(self):
        self.join()
        self.ann.save("Second")
        with self.pg.transaction():
            self.pg.execute("SELECT pg_advisory_xact_lock(hashtextextended('keel:shop', 0))")
            self.pg.execute(f"INSERT INTO {self.schema}.keel_entries(uid, project, seq, version, kind, title, body) VALUES (%s, 'shop', 1, 1, 'memory', 'First', '')",
                            (uuid.uuid4(),))
            errors = []

            def work():
                try:
                    self.ann.sync()
                except Exception as e:
                    errors.append(e)
            t = threading.Thread(target=work)
            t.start()
            time.sleep(0.5)
        t.join()
        self.assertEqual(errors, [])
        self.ann.sync()
        self.assertEqual(set(self.ann.entries()), {"First", "Second"})

    def test_an_answer_that_got_lost(self):
        self.join()
        self.ann.save("Once")
        self.ann.sync()
        c = keel_memdb.Store(self.ann.root, create=True).c                            # as if the answer of the server never came
        with c:
            c.execute("UPDATE team_map SET version=0, base=NULL")
            c.execute("UPDATE team_state SET value=0 WHERE key='seq'")
        self.ann.sync()
        self.assertEqual(self.pg.execute(f"SELECT count(*) FROM {self.schema}.keel_entries").fetchone()[0], 1)
        self.assertEqual(len(self.ann.entries()), 1)

    def test_offline_then_online(self):
        self.join()
        self.ann.configure(dict(self.conf, port=1))
        self.assertEqual(self.ann.team("sync")[0], 1)
        self.assertIn("another database", self.ann.team("status")[1])
        self.ann.configure(self.conf)
        with unittest.mock.patch.object(keel_team, "connect", side_effect=keel_team.TeamError("cannot connect: no route")):
            self.ann.save("Written on the train")
            self.assertEqual(self.ann.team("sync")[0], 1)
            out = self.ann.team("status")[1]
            self.assertIn("waiting to be sent: 1", out)
            self.assertIn("no route", out)
            t = time.time()
            keel_team.Background(self.ann.root).before_search()
            self.assertLess(time.time() - t, 3)
        self.assertEqual(self.ann.sync()["sent"], 1)
        self.assertNotIn("Last problem", self.ann.team("status")[1])

    def test_wrong_password(self):
        bad = "wrong-" + "pw-5521"
        self.ann.configure(dict(self.conf, password=bad))
        code, out = self.ann.team("init")
        self.assertEqual(code, 1)
        self.assertIn("cannot connect", out)
        self.assertNotIn(bad, out)

    def test_a_connection_without_tls_is_refused_by_default(self):
        self.ann.configure({k: v for k, v in self.conf.items() if k != "sslmode"})
        code, out = self.ann.team("init")
        self.assertEqual(code, 1)
        self.assertIn("SSL", out)

    def test_another_database_gets_nothing_by_accident(self):
        self.join()
        self.ann.save("For shop")
        self.ann.sync()
        self.ann.configure(dict(self.conf, project="other-client"))
        self.ann.save("After the change")
        self.assertEqual(self.ann.team("sync")[0], 1)
        out = self.ann.team("init")[1]
        self.assertIn("Nobody shares a project of this name", out)
        self.assertIn("sent 0", out)
        self.assertEqual(self.pg.execute(f"SELECT project, count(*) FROM {self.schema}.keel_entries GROUP BY project").fetchall(), [("shop", 1)])

    def test_secrets_are_masked_before_they_leave(self):
        self.join()
        key = "ghp_" + "a1B2c3D4e5" * 3 + "f6G7h8"
        ref = self.ann.save("Key")
        c = keel_memdb.Store(self.ann.root, create=True).c
        with c:
            c.execute("UPDATE entries SET body=? WHERE id=?", ("token " + key, int(ref[3:])))  # written past memory_save
        self.assertEqual(self.ann.sync()["sent"], 1)
        self.assertNotIn(key, self.pg.execute(f"SELECT body FROM {self.schema}.keel_entries").fetchone()[0])
        self.assertEqual(self.ann.sync()["sent"], 0)

    def test_withdraw(self):
        self.join()
        self.ann.save("Too much"), self.ann.save("Fine")
        self.ann.sync(), self.bob.sync()
        self.assertEqual(self.ann.team("withdraw", self.ann.ref("Too much"))[0], 0)
        self.bob.sync()
        self.assertEqual(set(self.bob.entries()), {"Fine"})
        self.assertEqual(set(self.ann.entries()), {"Too much", "Fine"})
        self.assertEqual(self.ann.sync()["sent"], 0)
        self.assertEqual(self.pg.execute(f"SELECT body FROM {self.schema}.keel_entries WHERE deleted").fetchall(), [("",)])

    def test_the_mcp_server_shares_by_itself(self):
        self.join()
        server = subprocess.Popen([sys.executable, str(MEMDB / "keel_memdb.py"), "--project", str(self.ann.root), "serve", "--store", "db"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, PYTHONPATH=os.environ.get("KEEL_TEST_PG_LIB", "")))
        self.addCleanup(server.stdout.close)

        def ask(method, **params):
            server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode() + b"\n")
            server.stdin.flush()
            return json.loads(server.stdout.readline())
        ask("initialize")
        ask("tools/call", name="memory_save", arguments={"kind": "memory", "title": "From the server", "body": "x"})
        for _ in range(50):
            if self.bob.sync()["fetched"]:
                break
            time.sleep(0.1)
        self.assertIn("From the server", self.bob.entries())
        server.stdin.close()
        self.assertEqual(server.wait(10), 0)


if __name__ == "__main__":
    unittest.main()
