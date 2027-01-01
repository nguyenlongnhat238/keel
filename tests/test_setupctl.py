"""End-to-end tests for setupctl (run: python3 tools/test.py)."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "keel"
SETUPCTL = PLUGIN / "scripts" / "setupctl.py"
sys.path.insert(0, str(PLUGIN / "scripts"))

import setupctl  # noqa: E402
from helpers import BASH, SH, SYSTEM_PATH, program, rmtree  # noqa: E402
from keel.engine import render  # noqa: E402
from keel.questions import load_bank  # noqa: E402
from keel.scan import load_stacks  # noqa: E402
from keel.util import sha256_file  # noqa: E402

GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "init.defaultBranch=master"]


def sh(*args, cwd=None):
    subprocess.run(list(args), cwd=cwd, check=True, capture_output=True)


def ctl(root, *args, stdin=None):
    """setupctl in this process: a new Python for each of some 350 calls is most of what the suite would wait for.
    `run_ctl` starts the real command; tests about exit codes, stdin and the environment use that."""
    out, err, old = io.StringIO(), io.StringIO(), sys.stdin
    sys.stdin = io.StringIO(stdin or "")
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            setupctl.main(["--root", str(root), *args])
    except SystemExit as e:
        if e.code not in (0, None):
            raise AssertionError(f"setupctl {args} failed: {e.code}\n{err.getvalue()}\n{out.getvalue()}")
    finally:
        sys.stdin = old
    return json.loads(out.getvalue())


def run_ctl(root, *args, **kw):
    return subprocess.run([sys.executable, str(SETUPCTL), "--root", str(root), *args], capture_output=True, text=True, **kw)


def make_multi(root):
    be, fe = root / "backend", root / "frontend"
    be.mkdir(parents=True)
    fe.mkdir()
    sh(*GIT, "init", "-q", cwd=be)
    sh("git", "remote", "add", "origin", "git@gitlab.example.com:team/backend.git", cwd=be)
    (be / "package.json").write_text(json.dumps({"dependencies": {"@nestjs/core": "11"},
                                                  "scripts": {"build": "nest build", "test": "jest", "lint": "eslint ."}}))
    (be / "pnpm-lock.yaml").write_text("")
    (be / ".env").write_text("DB_PASS=supersecret\n")
    sh("git", "add", "package.json", cwd=be)
    sh(*GIT, "commit", "-qm", "init", cwd=be)
    sh(*GIT, "init", "-q", cwd=fe)
    (fe / "package.json").write_text(json.dumps({"dependencies": {"next": "15", "react": "19"},
                                                  "scripts": {"build": "next build", "lint": "next lint"}}))
    (root / "docker-compose.yml").write_text("services:\n  api:\n    build: ./backend\n  db:\n    image: postgres\n")


def all_agents(root):
    """Specialists are opt-in: pick every one that is offered."""
    ctl(root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Use suggested table"}}')
    ctl(root, "answer", "--phase", "agents", stdin=json.dumps({"answers": {f"Q29{x}": "all" for x in "cdefg"}}))


def full_setup(root):
    ctl(root, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "Tiếng Việt (Khuyến nghị)"}}))
    ctl(root, "autofill")
    plan = ctl(root, "plan", "--out", str(root.parent / "stage"))
    res = ctl(root, "apply", "--staging", plan["staging"], stdin="{}")
    assert res["ok"], res
    return plan, res


SHARED = hashlib.sha256(repr((load_bank.__wrapped__(), load_stacks.__wrapped__())).encode()).hexdigest()


def tearDownModule():
    """The question bank and the stack files are read once and shared, so nothing may have changed them."""
    assert hashlib.sha256(repr((load_bank(), load_stacks())).encode()).hexdigest() == SHARED, "shared data was changed"


class EngineTest(unittest.TestCase):
    def test_blocks(self):
        tpl = "A\n{{#if x}}\nX={{x}}\n{{else}}\nnone\n{{/if}}\n{{#each xs as i}}\n- {{i.n}}{{#if @last}}.{{/if}}\n{{/each}}\n"
        self.assertEqual(render(tpl, {"x": 1, "xs": [{"n": "a"}, {"n": "b"}]}), "A\nX=1\n- a\n- b.\n")
        self.assertEqual(render(tpl, {"x": "", "xs": []}), "A\nnone\n")
        self.assertEqual(render('{{#if k == "v"}}yes{{/if}}', {"k": "v"}), "yes")


class SkillPermissionsTest(unittest.TestCase):
    def test_allowed_tools_name_exact_commands(self):
        """A rule matches the literal command, quotes included, so it must look like the command in the skill."""
        for name in ("setup", "setup-status", "setup-reset"):
            text = (SETUPCTL.parent.parent / "skills" / name / "SKILL.md").read_text()
            allowed = text.split("allowed-tools: ")[1].split("\n")[0]
            script = 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/setupctl.py" '
            self.assertIn(f"Bash({script}*)", allowed)
            self.assertIn(f"`{script}--root", text.split("---\n", 2)[2])
            for wide in ("Bash(python3 *)", "Bash(claude plugin *)", "Bash(*)"):
                self.assertNotIn(wide, allowed)


class PlainInputTest(unittest.TestCase):
    """Input without JSON: Claude Code asks for permission for any command that holds {" even in a quoted heredoc."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "proj"
        self.root.mkdir()
        make_multi(self.root)

    def tearDown(self):
        rmtree(self.tmp)

    def refused(self, root, *args, stdin):
        r = run_ctl(root, *args, input=stdin)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        return r.stderr

    def test_same_result_as_json(self):
        md = "# Title\n\nIt's `code`, $(x) | \"a\" && b\n\n@@ -1,3 +1 @@\n- item"
        payload = {"answers": {"Q25": ["Cho phép: đọc an toàn", "allow Bash(make *)"]}, "notes": {"Q25": "a\nb"},
                   "texts": {"context.summary": md, "docs.digest": ""}, "skip": ["Q25b"]}
        plain = ("@@ choices Q25\nCho phép: đọc an toàn\nallow Bash(make *)\n@@ note Q25\na\nb\n"
                 f"@@ text context.summary\n{md}\n\n@@ text docs.digest\n@@ skip Q25b\n")
        saved = []
        for i, text in enumerate((json.dumps(payload), plain)):
            root = self.tmp / f"r{i}"
            shutil.copytree(self.root, root)
            ctl(root, "answer", "--phase", "language", stdin="@@ answer Q1\nTiếng Việt\n")
            self.assertNotIn("errors", ctl(root, "answer", "--phase", "security", stdin=text))
            saved.append(json.loads((root / ".claude/keel/setup/answers.json").read_text()))
        self.assertEqual(saved[0]["lang"], "vi")
        self.assertEqual(saved[0]["values"]["context.summary"], md)
        self.assertEqual(saved[0]["values"]["security.bundles"], ["read"])
        for k in ("values", "notes", "asked", "custom", "defaults_used"):
            self.assertEqual(saved[0][k], saved[1][k], k)

    def test_mistakes_are_reported(self):
        for text in ("English\n", "@@ anwser Q1\nEnglish\n", "@@ answer Q1\n", "@@ answer Q1\na\n@@ answer Q1\nb\n",
                     "@@ skip Q1\ntext\n", '{"answers": '):
            self.assertIn("stdin", self.refused(self.root, "answer", "--phase", "language", stdin=text), text)
        self.assertFalse((self.root / ".claude/keel/setup/answers.json").exists())

    def test_apply_decisions(self):
        (self.root / "CLAUDE.md").write_text("mine\n")
        (self.root / ".claude/rules").mkdir(parents=True)
        (self.root / ".claude/rules/security.md").write_text("mine\n")
        ctl(self.root, "autofill")
        out = str(self.tmp / "s")
        ctl(self.root, "plan", "--out", out)
        self.assertIn("stdin", self.refused(self.root, "apply", "--staging", out, stdin="maybe .claude/rules/security.md\n"))
        self.assertTrue(ctl(self.root, "apply", "--staging", out, stdin="replace .claude/rules/security.md\n")["ok"])
        self.assertNotEqual((self.root / ".claude/rules/security.md").read_text(), "mine\n")

    def test_skill_uses_the_plain_form(self):
        skill = (SETUPCTL.parent.parent / "skills/setup/SKILL.md").read_text()
        self.assertNotIn("<<'JSON'", skill)
        for marker in ("@@ answer ", "@@ choices ", "@@ note ", "@@ text ", "@@ skip "):
            self.assertIn(marker, skill)


class ScanQuestionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "proj"
        self.root.mkdir()
        make_multi(self.root)

    def tearDown(self):
        rmtree(self.tmp)

    def test_scan(self):
        s = ctl(self.root, "scan")
        self.assertEqual(s["repo_count"], 2)
        repos = {r["id"]: r for r in s["repos"]}
        self.assertEqual(repos["backend"]["stack"], "nestjs")
        self.assertEqual(repos["frontend"]["stack"], "nextjs")
        self.assertNotIn("test", repos["frontend"]["commands"])
        self.assertEqual(repos["backend"]["remote_kind"], "gitlab")
        self.assertIn("backend/.env", s["env_files"])
        self.assertTrue(s["docker"]["present"])

    def test_language_first_and_alone(self):
        q = ctl(self.root, "questions", "--phase", "language")
        self.assertEqual([b["id"] for b in q["batch"]], ["Q1"])
        q = ctl(self.root, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "English"}}))
        self.assertEqual(q["lang"], "en")
        self.assertEqual([b["id"] for b in q["batch"]], ["Q1q"])
        q = ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1q\nFull\n")
        self.assertEqual({b["id"] for b in q["batch"]}, {"Q2", "Q3"})
        self.assertTrue(q["batch"][0]["ask"]["options"][0]["label"].endswith("(Recommended)"))

    def test_question_limits(self):
        ctl(self.root, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "Tiếng Việt"}}))
        for ph in ctl(self.root, "phases"):
            for _ in range(10):
                q = ctl(self.root, "questions", "--phase", ph["id"])
                if not q["batch"]:
                    break
                self.assertLessEqual(len(q["batch"]), 4)
                for b in q["batch"]:
                    a = b["ask"]
                    self.assertLessEqual(len(a["header"]), 12, a["header"])
                    self.assertTrue(2 <= len(a["options"]) <= 4, b["id"])
                    labels = [o["label"] for o in a["options"]]
                    self.assertEqual(len(labels), len(set(labels)), b["id"])
                ctl(self.root, "answer", "--phase", ph["id"], stdin=json.dumps({"skip": [b["id"] for b in q["batch"]]}))

    def test_multiselect_and_custom(self):
        ctl(self.root, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "Tiếng Việt"}}))
        ctl(self.root, "autofill", "--phase", "language", "context", "repos")
        q = ctl(self.root, "questions", "--phase", "security")
        ids = [b["id"] for b in q["batch"]]
        self.assertIn("Q25", ids)
        ctl(self.root, "answer", "--phase", "security", stdin=json.dumps({
            "answers": {"Q25": "Cho phép: đọc an toàn, Hỏi trước: git ghi, allow Bash(make *)"}}))
        ans = json.loads((self.root / ".claude/keel/setup/answers.json").read_text())
        self.assertEqual(ans["values"]["security.bundles"], ["read", "git_write"])
        self.assertIn("allow Bash(make *)", ans["values"]["security.custom_rules"])


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "proj"
        self.root.mkdir()
        make_multi(self.root)

    def tearDown(self):
        rmtree(self.tmp)

    def plan(self, name):
        return ctl(self.root, "plan", "--out", str(self.tmp / name))

    def test_compose_config_asks_and_upgrade_withdraws_only_our_allow(self):
        full_setup(self.root)
        rule, bare = "Bash(docker compose config *)", "Bash(docker compose config)"
        sp, stp = self.root / ".claude/settings.json", self.root / ".claude/keel/setup/state.json"
        fresh = json.loads(sp.read_text())["permissions"]
        self.assertFalse([r for r in fresh["allow"] if "compose config" in r])        # prints values interpolated from .env
        self.assertLessEqual({rule, bare}, set(fresh["ask"]))
        devops = SETUPCTL.parent.parent / "templates/agents/devops-engineer.md.tmpl"
        self.assertIn("`docker compose config --quiet`", devops.read_text())

        def upgrade(name, ours):
            """Rewind to what 0.11.0 left behind; `ours` = the state file says keel added the allow rule."""
            settings, state = json.loads(sp.read_text()), json.loads(stp.read_text())
            perms, contrib = settings["permissions"], state["contributions"][".claude/settings.json"]
            perms["ask"] = [r for r in perms["ask"] if r not in (rule, bare)]
            perms["allow"] = [r for r in perms["allow"] if r != rule] + [rule, "Bash(docker compose config --images)"]
            contrib = [c for c in contrib if c["value"] not in (rule, bare)]
            if ours:
                contrib.append({"op": "append", "path": ["permissions", "allow"], "value": rule})
            state["contributions"][".claude/settings.json"] = contrib
            state.pop("generated", None)
            sp.write_text(json.dumps(settings))
            stp.write_text(json.dumps(state))
            p = self.plan(name)
            self.assertTrue(ctl(self.root, "apply", "--staging", p["staging"], stdin="{}")["ok"])
            return json.loads(sp.read_text())["permissions"]

        for ours in (True, False):
            perms = upgrade(f"up-{ours}", ours)
            self.assertEqual(rule in perms["allow"], not ours)                        # a rule the user wrote is not ours to remove
            self.assertIn("Bash(docker compose config --images)", perms["allow"])
            self.assertLessEqual({rule, bare}, set(perms["ask"]))                     # ask wins over any allow left behind

    EXEC = {"Bash(docker exec *)", "Bash(docker compose exec *)"}

    def permissions(self, *choices):
        ctl(self.root, "phase-reset", "--phase", "security")
        ctl(self.root, "answer", "--phase", "security", stdin="@@ choices Q25\n" + "\n".join(choices) + "\n")
        ctl(self.root, "autofill")
        p = self.plan("perm")
        self.assertTrue(ctl(self.root, "apply", "--staging", p["staging"], stdin="")["ok"])
        return json.loads((self.root / ".claude/settings.json").read_text())["permissions"]

    UP = "Bash(docker compose up *)"

    def upgrade(self, name, change, legacy=False, new_ask=()):
        """The user edits settings.json, then a later version of keel (which also has the rules `new_ask`) is applied."""
        sp, stp = self.root / ".claude/settings.json", self.root / ".claude/keel/setup/state.json"
        settings, state = json.loads(sp.read_text()), json.loads(stp.read_text())
        change(settings)
        if legacy:
            state.pop("generated", None)                                              # up to 0.14.0 only the contributions were kept
        for rule in new_ask:                                                          # = the last setup did not have them yet
            settings["permissions"]["ask"].remove(rule)
            state["contributions"][".claude/settings.json"] = [c for c in state["contributions"][".claude/settings.json"] if c["value"] != rule]
            if "generated" in state:
                state["generated"][".claude/settings.json"]["permissions"]["ask"].remove(rule)
        sp.write_text(json.dumps(settings, indent=2))
        stp.write_text(json.dumps(state))
        p = self.plan(name)
        res = ctl(self.root, "apply", "--staging", p["staging"], stdin="{}")
        self.assertTrue(res["ok"])
        return json.loads(sp.read_text()), p, res

    def test_an_upgrade_does_not_bring_back_what_the_user_removed(self):
        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                rmtree(self.root)
                self.root.mkdir()
                make_multi(self.root)
                full_setup(self.root)

                def change(s):
                    perms = s["permissions"]
                    perms["ask"].remove(self.UP)
                    perms["allow"].append(self.UP)                                    # moved
                    perms["ask"].remove("Bash(git tag *)")                            # removed
                    s["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30           # tuned
                    del s["hooks"]["SessionStart"], s["attribution"]
                new = "Bash(docker rm *)"
                s, p, res = self.upgrade("up1", change, legacy, new_ask=[new])
                perms = s["permissions"]
                self.assertNotIn(self.UP, perms["ask"])
                self.assertIn(self.UP, perms["allow"])
                self.assertNotIn("Bash(git tag *)", perms["ask"])
                self.assertIn(new, perms["ask"])                                      # really new: added
                self.assertEqual(json.dumps(s["hooks"]).count("env_guard.py"), 1)
                self.assertIn('"timeout": 30', json.dumps(s["hooks"]))
                self.assertNotIn("SessionStart", s["hooks"])
                self.assertNotIn("attribution", s)
                left = {(x["path"], json.dumps(x["value"])) for x in p["left_out"]}   # said in the review
                self.assertIn(("permissions.ask", json.dumps(self.UP)), left)
                self.assertIn("SessionStart", " ".join(x["path"] for x in p["left_out"]))
                s2, _, _ = self.upgrade("up2", lambda s: None, new_ask=[new])         # and the next upgrade remembers
                self.assertEqual(s2, s)
                # undo, then upgrade again: what the undone version had added is new again, not "removed by the user"
                _, _, res = self.upgrade("up3", lambda s: None, new_ask=[new])
                ctl(self.root, "restore", res["backup"].rsplit("/", 1)[1], "--yes")
                self.assertNotIn(new, json.loads((self.root / ".claude/settings.json").read_text())["permissions"]["ask"])
                p = self.plan("up4")
                ctl(self.root, "apply", "--staging", p["staging"], stdin="{}")
                self.assertIn(new, json.loads((self.root / ".claude/settings.json").read_text())["permissions"]["ask"])

    def test_hooks_of_0_16_get_the_launcher_and_powershell(self):
        full_setup(self.root)
        sp, stp = self.root / ".claude/settings.json", self.root / ".claude/keel/setup/state.json"
        fresh = json.loads(sp.read_text())["hooks"]
        stp.write_text(old_hooks(stp.read_text()))
        s = json.loads(old_hooks(sp.read_text()))
        self.assertTrue(s["hooks"]["PreToolUse"][0]["hooks"][0]["command"].startswith("python3 "))
        s["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 mine.py"}]}
        s["hooks"]["PreToolUse"].append(mine)
        sp.write_text(json.dumps(s))
        p = self.plan("launch")
        ctl(self.root, "apply", "--staging", p["staging"], stdin="{}")
        now = json.loads(sp.read_text())["hooks"]
        fresh["PreToolUse"][0]["hooks"][0]["timeout"] = 30
        self.assertIn(mine, now["PreToolUse"])
        now["PreToolUse"].remove(mine)
        self.assertEqual(now, fresh)
        self.assertEqual([x["path"] for x in p["left_out"]], ["hooks.PreToolUse"])            # the entry the user tuned, as before

    def test_a_removed_mcp_server_stays_removed(self):
        full_setup(self.root)
        mp, stp = self.root / ".mcp.json", self.root / ".claude/keel/setup/state.json"
        mcp, state = json.loads(mp.read_text()), json.loads(stp.read_text())
        name = "keel-memory"
        del mcp["mcpServers"][name]
        mcp["mcpServers"]["mine"] = {"command": "x"}
        mp.write_text(json.dumps(mcp))
        state["contributions"][".mcp.json"] = [c for c in state["contributions"][".mcp.json"] if c["path"][-1] != "alwaysLoad"]
        state.pop("generated", None)                                                  # a key a later version adds must not revive a part of it
        stp.write_text(json.dumps(state))
        p = self.plan("mcp")
        ctl(self.root, "apply", "--staging", p["staging"], stdin="{}")
        self.assertNotIn(name, json.loads(mp.read_text())["mcpServers"])

    def test_docker_exec_is_the_users_choice(self):
        full_setup(self.root)
        sp, stp = self.root / ".claude/settings.json", self.root / ".claude/keel/setup/state.json"
        settings, state = json.loads(sp.read_text()), json.loads(stp.read_text())      # what 0.11.1 left behind
        perms = settings["permissions"]
        contrib = [c for c in state["contributions"][".claude/settings.json"] if str(c["value"]) not in self.EXEC]
        perms["allow"] = [r for r in perms["allow"] if r not in self.EXEC]
        perms["ask"] += [r for r in sorted(self.EXEC) if r not in perms["ask"]]
        state["contributions"][".claude/settings.json"] = contrib + [
            {"op": "append", "path": ["permissions", "ask"], "value": r} for r in sorted(self.EXEC)]
        state.pop("generated", None)
        sp.write_text(json.dumps(settings))
        stp.write_text(json.dumps(state))
        build, deps = "Allow: build/test/lint", "Ask: deps/docker"
        got = self.permissions(build, deps)
        self.assertLessEqual(self.EXEC, set(got["allow"]))
        self.assertFalse(self.EXEC & set(got["ask"]))
        self.assertLessEqual({"Bash(docker compose up *)", "Bash(docker compose run *)", "Bash(docker rm *)"}, set(got["ask"]))
        got = self.permissions(deps)                                                   # not picked: keel says nothing about it
        self.assertFalse(self.EXEC & set(got["ask"] + got["allow"]))
        got = self.permissions(build, deps, "ask Bash(docker exec *)")                 # the user's own rule stands, and ask wins
        self.assertIn("Bash(docker exec *)", got["ask"])

    def test_full_cycle(self):
        plan, res = full_setup(self.root)
        r = self.root
        for f in ("CLAUDE.md", ".claude/settings.json", ".claude/rules/security.md", ".claude/keel/hooks/env_guard.py",
                  ".claude/agents/explorer.md", ".claude/WORKLOG.md", ".mcp.json", "backend/CLAUDE.md"):
            self.assertTrue((r / f).is_file(), f)
        self.assertTrue(os.access(r / ".claude/keel/hooks/env_guard.py", os.X_OK))
        settings = json.loads((r / ".claude/settings.json").read_text())
        self.assertEqual(settings["attribution"], {"commit": "", "pr": ""})
        self.assertIn("Bash(git push *)", settings["permissions"]["ask"])
        self.assertIn("Read(./**/.env)", settings["permissions"]["deny"])
        self.assertIn("CLAUDE.md", (r / "backend/.git/info/exclude").read_text())
        agent = (r / ".claude/agents/explorer.md").read_text()
        self.assertTrue(agent.startswith("---\nname: explorer\n"))
        self.assertIn("model: haiku", agent)
        self.assertIn("generated-by: keel", agent)
        v = ctl(r, "validate")
        self.assertTrue(v["ok"], v)

        # idempotent
        p2 = self.plan("s2")
        self.assertEqual(set(p2["summary"]) - {"unchanged", "skip"}, set(), p2["summary"])

        # user edits are preserved silently while templates do not change
        with open(r / ".claude/GIT.md", "a") as f:
            f.write("- my own note\n")
        s = json.loads((r / ".claude/settings.json").read_text())
        s["permissions"]["allow"].append("Bash(make *)")
        (r / ".claude/settings.json").write_text(json.dumps(s, indent=2))
        p3 = self.plan("s3")
        self.assertEqual(set(p3["summary"]) - {"unchanged", "skip"}, set(), p3["summary"])

        # answer change -> GIT.md conflict (user edited) with clean 3-way merge; settings entry withdrawn
        ans_p = r / ".claude/keel/setup/answers.json"
        ans = json.loads(ans_p.read_text())
        ans["values"]["git.autocommit"] = "yes"
        ans["values"]["git.commit_style"] = "conventional"
        ans_p.write_text(json.dumps(ans, ensure_ascii=False))
        p4 = self.plan("s4")
        git = next(c for c in p4["changes"] if c["dest"] == ".claude/GIT.md")
        self.assertEqual(git["action"], "conflict")
        self.assertTrue(git["merge_clean"])
        res = ctl(r, "apply", "--staging", p4["staging"], stdin=json.dumps({".claude/GIT.md": "merge"}))
        self.assertTrue(res["ok"], res)
        gt = (r / ".claude/GIT.md").read_text()
        self.assertIn("- my own note", gt)
        self.assertIn("được tự commit", gt)
        s = json.loads((r / ".claude/settings.json").read_text())
        self.assertNotIn("Bash(git commit *)", s["permissions"]["ask"])
        self.assertIn("Bash(git commit *)", s["permissions"]["allow"])
        self.assertIn("Bash(make *)", s["permissions"]["allow"])
        p5 = self.plan("s5")
        self.assertEqual(set(p5["summary"]) - {"unchanged", "skip"}, set(), p5["summary"])

        # status
        st = ctl(r, "status")
        self.assertTrue(st["initialized"])
        self.assertTrue(all(p["status"] == "done" for p in st["phases"]))

        # reset: dry run lists, real run removes generated files, keeps workdata and user's settings entries
        (r / ".claude/memories/2026-01-01_1000-x.md").write_text("# x\n")
        dry = ctl(r, "reset")
        self.assertTrue(dry["dry_run"])
        self.assertTrue((r / "CLAUDE.md").exists())
        done = ctl(r, "reset", "--yes")
        self.assertFalse((r / "CLAUDE.md").exists())
        self.assertFalse((r / ".claude/agents/explorer.md").exists())
        self.assertFalse((r / ".mcp.json").exists())
        self.assertTrue((r / ".claude/memories/2026-01-01_1000-x.md").exists())
        self.assertTrue((r / ".claude/WORKLOG.md").exists())
        s = json.loads((r / ".claude/settings.json").read_text())
        self.assertEqual(s, {"permissions": {"allow": ["Bash(make *)"]}})
        self.assertNotIn("keel", (r / "backend/.git/info/exclude").read_text())
        # restore brings everything back
        ts = done["backup"].split("/")[-1]
        ctl(r, "restore", ts, "--yes")
        self.assertTrue((r / "CLAUDE.md").exists())
        self.assertTrue((r / ".claude/keel/setup/state.json").exists())

    def test_existing_config_is_merged_not_replaced(self):
        r = self.root
        (r / ".claude/agents").mkdir(parents=True)
        (r / ".claude/agents/explorer.md").write_text("---\nname: explorer\ndescription: mine\n---\nmine\n")
        (r / ".claude/settings.json").write_text(json.dumps({"model": "opus", "permissions": {"allow": ["Bash(make *)"]},
                                                              "attribution": {"commit": "by me"}}))
        (r / "CLAUDE.md").write_text("# My project\n\nmy rules\n")
        ctl(r, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "English"}}))
        ctl(r, "autofill")
        p = self.plan("st")
        acts = {c["dest"]: c for c in p["changes"]}
        self.assertEqual(acts[".claude/agents/explorer.md"]["action"], "name_conflict")
        self.assertEqual(acts["CLAUDE.md"]["mode"], "block_md")
        self.assertEqual(acts[".claude/settings.json"]["action"], "conflict_json")
        res = ctl(r, "apply", "--staging", p["staging"], stdin="{}")
        self.assertTrue(res["ok"], res)
        self.assertEqual((r / ".claude/agents/explorer.md").read_text(), "---\nname: explorer\ndescription: mine\n---\nmine\n")
        self.assertIn("name: pk-explorer", (r / ".claude/agents/pk-explorer.md").read_text())
        md = (r / "CLAUDE.md").read_text()
        self.assertTrue(md.startswith("# My project\n\nmy rules\n"))
        self.assertIn("<!-- keel:start -->", md)
        s = json.loads((r / ".claude/settings.json").read_text())
        self.assertEqual(s["model"], "opus")
        self.assertEqual(s["attribution"]["commit"], "by me")  # kept (default decision)
        self.assertIn("Bash(make *)", s["permissions"]["allow"])
        self.assertTrue(list((r / ".claude/.backup").iterdir()))
        # reset restores the user's files to their original content
        ctl(r, "reset", "--yes")
        self.assertEqual((r / "CLAUDE.md").read_text(), "# My project\n\nmy rules\n")
        s = json.loads((r / ".claude/settings.json").read_text())
        self.assertEqual(s, {"model": "opus", "permissions": {"allow": ["Bash(make *)"]}, "attribution": {"commit": "by me"}})
        self.assertTrue((r / ".claude/agents/explorer.md").exists())
        self.assertFalse((r / ".claude/agents/pk-explorer.md").exists())


class TicketMcpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        make_multi(self.root)
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(self.root, "autofill")

    def tearDown(self):
        rmtree(self.tmp)

    def setup_with(self, **values):
        """Set answers, then plan and apply. Returns (servers or None, start-task text)."""
        p = self.root / ".claude/keel/setup/answers.json"
        a = json.loads(p.read_text())
        a["values"].update({k.replace("__", "."): v for k, v in values.items()})
        p.write_text(json.dumps(a))
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "stage"))
        self.assertTrue(ctl(self.root, "apply", "--staging", plan["staging"], stdin="")["ok"])
        f = self.root / ".mcp.json"
        return (set(json.loads(f.read_text())["mcpServers"]) if f.exists() else None,
                (self.root / ".claude/skills/start-task/SKILL.md").read_text())

    def test_only_mcp_json_adds_ticket_servers(self):
        every = {"tickets__platforms": ["jira", "gitlab", "github", "linear"], "tickets__other": "Trello"}
        servers = {"atlassian", "gitlab", "github", "linear", "trello"}
        for store, memory in (("db", {"keel-memory"}), ("files", set())):
            for choice in ("have_connector", "none", "mcp_json"):
                got, task = self.setup_with(tickets__mcp=choice, workflow__memory_store=store, **every)
                self.assertEqual(got or set(), memory | (servers if choice == "mcp_json" else set()), (store, choice))
                self.assertEqual("connector" in task, choice == "have_connector")
                self.assertEqual("configured MCP server" in task, choice == "mcp_json")
                self.assertEqual("Ask the user for a short description if the arguments" in task, choice == "none")

    def test_servers_added_by_mistake_are_withdrawn(self):
        """0.11.1 wrote atlassian whatever the answer was; what the user added stays."""
        for store in ("db", "files"):
            got, _ = self.setup_with(tickets__platforms=["jira"], tickets__mcp="mcp_json", workflow__memory_store=store)
            self.assertIn("atlassian", got)
            f = self.root / ".mcp.json"
            data = json.loads(f.read_text())
            data["mcpServers"]["mine"] = {"type": "http", "url": "https://example.com/mcp"}
            f.write_text(json.dumps(data))
            got, _ = self.setup_with(tickets__mcp="have_connector")
            self.assertEqual(got, {"mine"} | ({"keel-memory"} if store == "db" else set()))
        self.assertIn("unchanged", ctl(self.root, "plan", "--out", str(self.tmp / "again"))["summary"])
        self.assertEqual(self.setup_with()[0], {"mine"})

    def test_other_platform_alone_is_asked_about_mcp(self):
        root = self.tmp / "no-remote"
        (root / "app").mkdir(parents=True)
        sh(*GIT, "init", "-q", cwd=root / "app")
        ctl(root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        q = ctl(root, "answer", "--phase", "tickets", stdin="@@ choices Q20\nTrello\n")
        self.assertIn("Q21", [b["id"] for b in q["batch"]])


class AnswerAgainTest(unittest.TestCase):
    """Answering a question again replaces the whole answer: options, the text under Other and the note."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        make_multi(self.root)
        self.answer("language", "@@ answer Q1\nEnglish\n")

    def tearDown(self):
        rmtree(self.tmp)

    def answer(self, phase, text):
        r = ctl(self.root, "answer", "--phase", phase, stdin=text)
        self.assertNotIn("errors", r)
        return r

    def saved(self):
        return json.loads((self.root / ".claude/keel/setup/answers.json").read_text())

    def ask_again(self, phase, qid):
        ctl(self.root, "phase-reset", "--phase", phase)
        return next(b for b in ctl(self.root, "questions", "--phase", phase)["batch"] if b["id"] == qid)

    def test_other_and_note_are_replaced(self):
        self.answer("security", "@@ choices Q25\nAllow: safe reads\nask Bash(foo *)\n@@ note Q25\nbecause of foo\n")
        a = self.saved()
        self.assertEqual((a["values"]["security.custom_rules"], a["notes"]["Q25"]), ("ask Bash(foo *)", "because of foo"))
        b = self.ask_again("security", "Q25")
        self.assertIn("ask Bash(foo *)", b["ask"]["question"])               # nothing is lost without the user seeing it
        self.assertEqual((b["saved_other"], b["saved_note"]), ("ask Bash(foo *)", "because of foo"))
        r = self.answer("security", "@@ choices Q25\nAllow: safe reads\n@@ note Q25\n")
        self.assertEqual(r["dropped"], [{"id": "Q25", "other": "ask Bash(foo *)", "note": "because of foo"}])
        a = self.saved()
        self.assertNotIn("security.custom_rules", a["values"])
        self.assertNotIn("Q25", {**a["custom"], **a["notes"]})
        ctl(self.root, "autofill")
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "s"))
        self.assertNotIn("foo", (Path(plan["staging"]) / "files/.claude/settings.json").read_text())

    def test_skipping_keeps_the_previous_answer(self):
        self.answer("security", "@@ choices Q25\nAllow: safe reads\nask Bash(foo *)\n@@ note Q25\nn\n")
        ctl(self.root, "phase-reset", "--phase", "security")
        self.answer("security", "@@ skip Q25\n")
        a = self.saved()
        self.assertEqual((a["values"]["security.custom_rules"], a["notes"]["Q25"]), ("ask Bash(foo *)", "n"))

    def test_only_other_replaces_the_options(self):
        self.answer("tickets", "@@ choices Q20\nGitLab Issues\n")
        ctl(self.root, "phase-reset", "--phase", "tickets")
        self.answer("tickets", "@@ choices Q20\nTrello\n")
        v = self.saved()["values"]
        self.assertEqual((v["tickets.platforms"], v["tickets.other"]), ([], "Trello"))

    def test_repo_commands(self):
        self.answer("repos", "@@ answer Q11@backend\ntest=make t\n")
        ctl(self.root, "autofill")
        ctl(self.root, "phase-reset", "--phase", "repos")
        self.answer("repos", "@@ answer Q11@backend\nUse detected\n")
        self.assertNotIn("repos.backend.commands_custom", self.saved()["values"])

        def commands():
            plan = ctl(self.root, "plan", "--out", str(self.tmp / "s"))
            return (Path(plan["staging"]) / "files/backend/CLAUDE.md").read_text()
        self.assertNotIn("make t", commands())
        p = self.root / ".claude/keel/setup/answers.json"                         # left behind by 0.11.1
        a = self.saved()
        a["values"]["repos.backend.commands_custom"] = "test=make t"
        p.write_text(json.dumps(a))
        self.assertNotIn("make t", commands())

    def test_text_collected_in_chat_is_not_an_other_value(self):
        """context.links is both the Other target of Q5 and the text asked for in chat."""
        self.answer("context", "@@ text context.links\n- [a](https://a.example)\n@@ answer Q5\nLater\n")
        ctl(self.root, "phase-reset", "--phase", "context")
        self.answer("context", "@@ answer Q5\nLater\n")
        self.assertIn("a.example", self.saved()["values"]["context.links"])

    def test_new_options_after_an_upgrade_keep_the_rest(self):
        self.answer("agents", "@@ answer Q29\nUse suggested table\n")
        self.answer("agents", "@@ choices Q29d\ndebugger\n@@ note Q29d\nkeep\n")
        p = self.root / ".claude/keel/setup/answers.json"
        a = self.saved()
        a["offered"]["Q29d"] = [x for x in a["offered"]["Q29d"] if x != "upgrade-engineer"]   # as if it was added later
        p.write_text(json.dumps(a))
        self.answer("agents", "@@ choices Q29d\nupgrade-engineer\n")
        a = self.saved()
        self.assertEqual(sorted(a["values"]["agents.dev"]), ["debugger", "upgrade-engineer"])
        self.assertEqual(a["notes"]["Q29d"], "keep")


class BaseBranchTest(unittest.TestCase):
    """The integration branch may exist on the remote only: a fresh clone has just the default branch."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "ws"
        self.root.mkdir()

    def tearDown(self):
        rmtree(self.tmp)

    def clone(self, name, *branches, remote="origin"):
        src, dst = self.tmp / f"{name}-src", self.root / name
        src.mkdir()
        (src / "app.py").write_text("x = 1\n")
        sh(*GIT, "init", "-q", "-b", "master", cwd=src)
        sh("git", "add", "-A", cwd=src)
        sh(*GIT, "commit", "-qm", "init", cwd=src)
        for b in branches:
            sh(*GIT, "checkout", "-q", "-b", b, cwd=src)
            sh(*GIT, "commit", "-q", "--allow-empty", "-m", b, cwd=src)
        sh("git", "checkout", "-q", "master", cwd=src)
        sh("git", "clone", "-q", "-o", remote, str(src), str(dst), cwd=self.tmp)
        return dst

    def actions(self):
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(self.root, "answer", "--phase", "git", stdin="@@ answer Q14\nmaster + testing\n")
        ctl(self.root, "autofill")
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "s"))
        return {a["repo"]: a for a in plan["post_actions"] if a["kind"] == "git_branch"}

    def test_remote_branch_is_tracked_not_recreated(self):
        a, b = self.clone("a", "testing"), self.clone("b", "testing", remote="company/git")
        self.clone("c", "feature/testing")
        local = self.clone("d", "testing")
        sh("git", "branch", "-q", "testing", "origin/testing", cwd=local)
        acts = self.actions()
        self.assertEqual(set(acts), {"a", "b", "c"})
        self.assertEqual(acts["a"]["commands"], ['git -C "a" branch --track testing origin/testing'])
        self.assertEqual(acts["b"]["commands"], ['git -C "b" branch --track testing company/git/testing'])
        for x in acts.values():
            self.assertIn("git fetch", x["info"])                          # refs may be old, and keel does not fetch
        for repo, name in ((a, "a"), (b, "b")):
            sh(SH, "-c", acts[name]["commands"][0], cwd=self.root)
            subject = subprocess.run(["git", "log", "-1", "--format=%s", "testing"], cwd=repo, capture_output=True, text=True)
            self.assertEqual(subject.stdout.strip(), "testing")

    def test_missing_branch_in_a_workspace_is_only_reported(self):
        self.clone("a", "testing")
        self.clone("docs")
        act = self.actions()["docs"]
        self.assertNotIn("commands", act)                                     # this repo may have one branch on purpose
        self.assertNotIn("confirm", act)
        self.assertIn("repos.docs.strategy", act["info"])

    def test_missing_branch_in_a_single_repo_is_still_offered(self):
        self.clone("a")
        self.assertEqual(self.actions()["a"]["commands"], ['git -C "a" branch testing master'])

    def test_strategy_of_one_repo(self):
        self.clone("a", "testing"), self.clone("docs"), self.clone("site"), self.clone("lib")
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(self.root, "answer", "--phase", "git", stdin="@@ text repos.docs.strategy\nTrunk-based\n@@ text repos.site.strategy\nmaster\n"
            "@@ text repos.lib.strategy\nmaster + staging (merge: rebase)\n")
        acts = self.actions()
        self.assertEqual(set(acts), {"a", "lib"})
        self.assertEqual(acts["lib"]["commands"], ['git -C "lib" branch staging master'])   # asked for by name: offered
        files = self.tmp / "s/files"
        git_md = (files / ".claude/GIT.md").read_text()
        self.assertIn("- `docs`: `master` only (squash)", git_md)             # trunk: the branch this repo really has
        self.assertIn("- `site`: `master` only (squash)", git_md)
        self.assertIn("- `lib`: from `staging` and back into it, production `master` (rebase)", git_md)
        for skill in ("start-task", "finish-task"):
            self.assertIn("`docs` → `master`", (files / f".claude/skills/{skill}/SKILL.md").read_text())
        ctl(self.root, "answer", "--phase", "git", stdin="@@ text repos.docs.strategy\n\n@@ text repos.site.strategy\n\n@@ text repos.lib.strategy\n\n")
        self.actions()
        self.assertNotIn("own flow (", (files / ".claude/GIT.md").read_text())

    def test_same_branch_on_two_remotes(self):
        a = self.clone("a", "testing", remote="fork")
        sh("git", "remote", "add", "origin", str(self.tmp / "a-src"), cwd=a)
        sh("git", "fetch", "-q", "origin", cwd=a)
        act = self.actions()["a"]
        self.assertEqual(act["commands"], ['git -C "a" branch --track testing origin/testing'])
        self.assertIn("fork/testing", act["info"])


class CodeInSubfolderTest(unittest.TestCase):
    MANAGE = "#!/usr/bin/env python\nimport os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'x')\n"
    NEXT = json.dumps({"dependencies": {"next": "15"}, "scripts": {"build": "next build", "lint": "next lint"}})

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "ws"

    def tearDown(self):
        rmtree(self.tmp)

    def repo(self, name, **files):
        return self.repo_files(name, {k.replace("__", "/"): v for k, v in files.items()})

    def repo_files(self, name, files):
        d = self.root / name
        for f, t in files.items():
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text(t)
        sh(*GIT, "init", "-q", cwd=d)
        return d

    def scan(self, name):
        return next(r for r in ctl(self.root, "scan")["repos"] if r["name"] == name)

    def django(self, name="api", **more):
        return self.repo_files(name, {"app/manage.py": self.MANAGE, "app/requirements.txt": "Django==5.1\npsycopg==3.2\n", "README.md": "x",
                                      "docker-compose.yml": "services: {}\n", **{k.replace("__", "/"): v for k, v in more.items()}})

    def staged(self):
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(self.root, "autofill", "--phase", "language", "legacy", "context", "repos", "security", "git", "tickets", "docker", "architecture")
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ answer Q29\nUse suggested table\n")
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ choices Q29d\nStack engineers\n")
        ctl(self.root, "autofill")
        return Path(ctl(self.root, "plan", "--out", str(self.tmp / "s"))["staging"]) / "files"

    def test_django_one_level_down(self):
        self.django()
        r = self.scan("api")
        self.assertEqual((r["stack"], r["code_dir"], r["package_manager"], r["role_hint"]), ("django", "app", "pip", "backend"))
        self.assertEqual(r["commands"], {"install": "cd app && pip install -r requirements.txt", "dev": "cd app && python manage.py runserver",
                                         "test": "cd app && python manage.py test"})
        files = self.staged()
        self.assertIn("| Django | `cd app && python manage.py test` |", (files / "CLAUDE.md").read_text())
        engineer = (files / ".claude/agents/django-engineer.md").read_text()
        self.assertIn("django 5.1", engineer)                               # versions and libraries come from app/ too
        self.assertIn("psycopg", engineer)

    def test_commands_follow_what_the_repo_has(self):
        cases = {"a": ({"manage.py": self.MANAGE, "requirements.txt": "django\npytest-django\nruff\n"}, "pip", "pytest", "ruff check ."),
                 "b": ({"manage.py": self.MANAGE, "uv.lock": "", "pyproject.toml": "[project]\ndependencies = ['django']\n"}, "uv", "uv run python manage.py test", None),
                 "c": ({"manage.py": self.MANAGE, "poetry.lock": "", "pyproject.toml": "[tool.poetry]\n[tool.pytest.ini_options]\n[tool.ruff]\n"},
                       "poetry", "poetry run pytest", "poetry run ruff check ."),
                 "d": ({"manage.py": self.MANAGE, "requirements/base.txt": "django\n", "requirements/dev.txt": "-r base.txt\nflake8\n"}, "pip", "python manage.py test", "flake8"),
                 "e": ({"manage.py": self.MANAGE}, None, "python manage.py test", None),
                 "f": ({"requirements.txt": "flask\n"}, "pip", None, None)}
        for name, (files, *_) in cases.items():
            self.repo_files(name, files)
        repos = {r["name"]: r for r in ctl(self.root, "scan")["repos"]}
        for name, (_, pm, test, lint) in cases.items():
            r = repos[name]
            self.assertEqual((r["package_manager"], r["commands"].get("test"), r["commands"].get("lint")), (pm, test, lint), name)
            self.assertEqual("uv" in str(r["commands"]), pm == "uv", name)

    def test_folders_that_are_not_the_code(self):
        self.repo_files("x", {f"{d}/manage.py": self.MANAGE for d in ("node_modules", "venv", ".venv", "vendor", "docs", ".hidden", "a/b")})
        self.repo_files("sub", {"lib/manage.py": self.MANAGE, "lib/.git": "gitdir: ../x\n"})   # a submodule is its own repo
        self.assertIsNone(self.scan("x")["stack"])
        self.assertIsNone(self.scan("sub")["stack"])

    def test_requirements_at_the_root(self):
        self.repo_files("api", {"src/manage.py": self.MANAGE, "requirements.txt": "django==4.2\npytest\n"})
        r = self.scan("api")
        self.assertEqual((r["stack"], r["code_dir"], r["package_manager"]), ("django", "src", "pip"))
        self.assertEqual((r["commands"]["install"], r["commands"]["test"]), ("pip install -r requirements.txt", "cd src && pytest"))

    def test_node_in_a_subfolder(self):
        self.repo_files("shop", {"web/package.json": self.NEXT, "web/package-lock.json": "{}", "docker-compose.yml": ""})
        r = self.scan("shop")
        self.assertEqual((r["stack"], r["package_manager"], r["commands"]["lint"]), ("nextjs", "npm", "cd web && npm run lint"))

    def test_different_stacks_are_asked_not_guessed(self):
        self.django("shop", web__package_json="")
        (self.root / "shop/web/package_json").unlink()
        (self.root / "shop/web/package.json").write_text(self.NEXT)
        r = self.scan("shop")
        self.assertIsNone(r["stack"])
        self.assertEqual(r["stack_candidates"], [{"stack": "django", "dir": "app"}, {"stack": "nextjs", "dir": "web"}])
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        batch = {b["id"]: b for b in ctl(self.root, "questions", "--phase", "repos")["batch"]}
        labels = [o["label"] for o in batch["Q8s@shop"]["ask"]["options"]]
        self.assertEqual(len(labels), 3)
        self.assertFalse(any("Recommended" in x for x in labels))
        nxt = ctl(self.root, "answer", "--phase", "repos", stdin=f"@@ answer Q8s@shop\n{next(x for x in labels if 'Next' in x)}\n@@ answer Q8@shop\nWeb frontend\n")
        r = self.scan("shop")
        self.assertEqual((r["stack"], r["code_dir"]), ("nextjs", "web"))
        self.assertIn("cd web && ", str([b["ask"]["question"] for b in nxt["batch"] if b["id"] == "Q11@shop"]))   # already in this answer

    def test_declared_stack_wins_everywhere(self):
        self.repo_files("api", {"src/core/manage.py": self.MANAGE, "src/core/requirements.txt": "django\n", "x.py": ""})
        self.repo_files("web", {"package.json": self.NEXT, "package-lock.json": "{}"})
        self.assertIsNone(self.scan("api")["stack"])
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(self.root, "answer", "--phase", "repos", stdin="@@ text repos.api.stack\nDjango\n@@ text repos.api.code_dir\nsrc/core\n@@ text repos.web.stack\nvue-vite\n")
        api, web = self.scan("api"), self.scan("web")
        self.assertEqual((api["stack"], api["stack_name"], api["code_dir"], api["commands"]["test"]),
                         ("django", "Django", "src/core", "cd src/core && python manage.py test"))
        self.assertEqual((web["stack"], web["stacks_matched"]), ("vue-vite", ["vue-vite"]))
        files = self.staged()
        table = (files / "CLAUDE.md").read_text()
        self.assertIn("| Django |", table)
        self.assertNotIn("Next.js", table)
        agents = {p.name for p in (files / ".claude/agents").iterdir()}
        self.assertIn("django-engineer.md", agents)
        self.assertNotIn("nextjs-engineer.md", agents)
        self.assertIn("Bash(python manage.py test *)", (files / ".claude/settings.json").read_text())
        ctl(self.root, "answer", "--phase", "repos", stdin="@@ text repos.api.stack\nCOBOL\n@@ text repos.web.stack\nnone\n")
        api, web = self.scan("api"), self.scan("web")
        self.assertEqual((api["stack"], api["stack_name"], web["stack"], web["stack_name"]), (None, "COBOL", None, None))

    def test_repos_without_code_are_not_asked(self):
        self.repo_files("site", {"index.html": "<p>", "js/a.js": ""})
        self.repo_files("notes", {"README.md": "x"})
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        self.assertNotIn("Q8s", str([b["id"] for b in ctl(self.root, "questions", "--phase", "repos")["batch"]]))


class DocTitleTest(unittest.TestCase):
    def test_order(self):
        sys.path.insert(0, str(MEMDB.parent))
        try:
            from keel_memdb import doc_title
        finally:
            sys.path.pop(0)
        long = "Rotate the shared secrets of every service " * 5
        cases = [("---\nname: project-secrets-669\ntitle: Real title\ndescription: d\n---\n# H\n", "Real title"),
                 ("---\nname: project-secrets-669\ndescription: \"Rotate secrets\"\n---\n# H\n", "Rotate secrets"),
                 ("---\nname: project-secrets-669\n---\ntext\n## Heading\n", "Heading"),
                 ("---\nname: project-secrets-669\n---\nno heading\n", "project-secrets-669"),
                 ("---\ndescription: >-\n  Folded text\n  goes on\nname: x\n---\n", "Folded text goes on"),
                 ("---\ndescription:\nname: x\nmetadata:\n  title: nested\n---\n# H\n", "H"), ("no frontmatter\n", "file-stem"), ("# Only\n", "Only")]
        for text, want in cases:
            self.assertEqual(doc_title(text, "file-stem"), want)
        short = doc_title(f"---\nname: x\ndescription: {long}\n---\n", "f")
        self.assertTrue(len(short) <= 101 and short.endswith("…") and long.startswith(short[:-1]), short)


class EnvInDocsTest(unittest.TestCase):
    """Instructions such as `. .env` stop working once the hook is on: say so before it is written."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        make_multi(self.root)

    def tearDown(self):
        rmtree(self.tmp)

    def test_warned_in_plan_and_validate(self):
        files = {".claude/skills/deploy/SKILL.md": "---\nname: deploy\ndescription: d\n---\nRun `. .env` first.\n\n```bash\n$ set -a; source ./api/.env.local\n```\n",
                 ".claude/rules/ok.md": "Copy `.env.example`; the file `.env` holds the keys.\n`cat .env.example`\n```python\nopen('.env')\n```\n"
                                        "Use `.claude/keel/hooks/env-keys.sh .env`. Never run cat .env\n",
                 "backend/CLAUDE.md": "# B\n```\nexport $(cat .env | xargs)\n```\n", ".claude/data/x.md": "`. .env`\n", "CLAUDE.md": "`git commit -m 'x .env'`\n"}
        for f, t in files.items():
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            (self.root / f).write_text(t)
        full_setup(self.root)
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "s"))
        want = {(".claude/skills/deploy/SKILL.md", 5, ".env"), (".claude/skills/deploy/SKILL.md", 8, "api/.env.local"), ("backend/CLAUDE.md", 3, ".env")}
        got = {(x["file"], x["line"], x["env"].replace("./", "")) for x in plan["env_guard_conflicts"]}
        self.assertEqual({x for x in got if x[0] != "backend/CLAUDE.md"}, {x for x in want if x[0] != "backend/CLAUDE.md"})
        self.assertEqual({(f, e) for f, _, e in got}, {(f, e) for f, _, e in want})
        warn = [w for w in ctl(self.root, "validate")["warnings"] if "env guard" in w]
        self.assertEqual(len(warn), 3)


class RepoCommandsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        rmtree(self.tmp)

    def site(self, name, **scripts):
        root = self.tmp / name
        (root / "site").mkdir(parents=True)
        (root / "site/package.json").write_text(json.dumps({"dependencies": {"express": "4"}, "scripts": scripts}))
        (root / "site/package-lock.json").write_text("{}")
        sh(*GIT, "init", "-q", cwd=root / "site")
        return root

    def staged(self, root, answer):
        ctl(root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(root, "answer", "--phase", "repos", stdin=f"@@ answer Q11@site\n{answer}\n")
        ctl(root, "autofill")
        out = Path(ctl(root, "plan", "--out", str(self.tmp / "stage" / root.name))["staging"]) / "files"
        return {p: (out / p).read_text() for p in ("CLAUDE.md", "site/CLAUDE.md", ".claude/CONTEXT.md")}

    def test_npm_placeholder_is_not_a_test_command(self):
        fakes = ['echo "No test specified" && exit 0', 'echo "Error: no test specified" && exit 1', "echo 'no test specified'",
                 'echo \\"Error: no test specified\\" && exit 1']
        for i, fake in enumerate(fakes):
            root = self.site(f"p{i}", test=fake, lint="eslint .")
            repo = ctl(root, "scan")["repos"][0]
            self.assertEqual(repo["commands"], {"install": "npm install", "lint": "npm run lint"}, fake)
        for real in ("jest", 'echo "no test specified" && jest', "echo start; vitest run"):
            i += 1
            repo = ctl(self.site(f"p{i}", test=real), "scan")["repos"][0]
            self.assertEqual(repo["commands"], {"install": "npm install", "test": "npm test"}, real)

    def test_placeholder_never_reaches_the_documents(self):
        root = self.site("p", test='echo "No test specified" && exit 0', build="b", lint="l")
        files = self.staged(root, "dev=npm start; build=npm run build; lint=npm run lint")
        for name, text in files.items():
            self.assertNotRegex(text, r"npm test|run test\b", name)
        self.assertIn("| `npm run lint` |", files["CLAUDE.md"])
        self.assertIn("`npm start`", files["site/CLAUDE.md"])

    def test_empty_value_removes_a_detected_command(self):
        for i, word in enumerate(("", " ", "none")):
            files = self.staged(self.site(f"p{i}", test="jest", build="b", lint="l"), f"test={word}; dev=npm start")
            self.assertNotRegex(files["site/CLAUDE.md"], r"\| test \||``|none", word)
            self.assertIn("| build | `npm run build` |", files["site/CLAUDE.md"])
            self.assertIn("| `npm run lint` |", files["CLAUDE.md"])

    def test_one_custom_command_keeps_the_detected_ones(self):
        text = self.staged(self.site("p", test="jest", build="b", lint="l"), "test=make t")["site/CLAUDE.md"]
        for cmd in ("make t", "npm run build", "npm run lint"):
            self.assertIn(f"`{cmd}`", text)


class RootRepoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "single"
        self.root.mkdir()
        sh(*GIT, "init", "-q", cwd=self.root)
        (self.root / "go.mod").write_text("module example.com/x\n")

    def tearDown(self):
        rmtree(self.tmp)

    def test_hidden_via_info_exclude(self):
        full_setup(self.root)
        exclude = (self.root / ".git/info/exclude").read_text()
        self.assertIn(".claude/", exclude)
        self.assertIn("claude-docs/", exclude)
        self.assertFalse((self.root / ".gitignore").exists())
        self.assertTrue((self.root / "claude-docs/README.md").exists())
        st = subprocess.run(["git", "status", "--porcelain"], cwd=self.root, capture_output=True, text=True).stdout
        self.assertNotIn("claude", st.lower())
        self.assertTrue(ctl(self.root, "validate")["ok"])

    def test_visible_with_gitignore_when_allowed(self):
        ctl(self.root, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "English"}}))
        ctl(self.root, "autofill", "--phase", "language", "context", "repos")
        ctl(self.root, "answer", "--phase", "security", stdin=json.dumps({"answers": {"Q24": "Yes"}}))
        ctl(self.root, "answer", "--phase", "security", stdin=json.dumps({"answers": {"Q23": "Yes (Recommended)"}}))
        ctl(self.root, "autofill")
        p = ctl(self.root, "plan", "--out", str(self.tmp / "st"))
        ctl(self.root, "apply", "--staging", p["staging"], stdin="{}")
        gi = (self.root / ".gitignore").read_text()
        self.assertIn(".claude/settings.local.json", gi)
        s = json.loads((self.root / ".claude/settings.json").read_text())
        self.assertNotIn("attribution", s)
        self.assertTrue(ctl(self.root, "validate")["ok"])


class EmptyAndScaffoldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "empty"
        self.root.mkdir()

    def tearDown(self):
        rmtree(self.tmp)

    def test_empty_defers_repo_phase(self):
        full_setup(self.root)
        phases = {p["id"]: p["status"] for p in ctl(self.root, "phases")}
        self.assertEqual(phases["repos"], "deferred")                            # autofill never plans a scaffold
        self.assertEqual(ctl(self.root, "next-phase", "--include-deferred")["phase"], "repos")
        self.assertIsNone(ctl(self.root, "next-phase")["phase"])

    def drive(self, answers, phase="repos"):
        """Answer batches until the phase is done; unanswered questions take their defaults. Returns asked ids."""
        seen = {}
        for _ in range(20):
            q = ctl(self.root, "questions", "--phase", phase)
            if not q["batch"]:
                return seen
            for b in q["batch"]:
                seen[b["id"]] = b
            ids = [b["id"] for b in q["batch"]]
            ctl(self.root, "answer", "--phase", phase, stdin=json.dumps(
                {"answers": {k: answers[k] for k in ids if k in answers}, "skip": [k for k in ids if k not in answers]}))
        raise AssertionError("phase did not finish")

    def start(self):
        ctl(self.root, "answer", "--phase", "language", stdin=json.dumps({"answers": {"Q1": "English"}}))
        ctl(self.root, "autofill", "--phase", "language", "legacy", "context")

    def test_scaffold_questions_and_plan(self):
        self.start()
        q = ctl(self.root, "questions", "--phase", "repos")
        self.assertEqual([b["id"] for b in q["batch"]], ["Q10"])
        self.assertTrue(q["batch"][0]["ask"]["options"][0]["label"].startswith("Plan & set up source"))  # recommended
        seen = self.drive({"Q10": "Plan & set up source", "S1": "Multi-repo", "S2": ["Backend API", "Web frontend"],
                           "S3l@backend": "Node.js (TypeScript)", "S3@backend": "Express", "S3@web": "Next.js",
                           "S5v@backend": "Express 4", "S11l@backend": ["zod", "pino"], "S12": "No"})
        langs = [o["label"] for o in seen["S3l@backend"]["ask"]["options"]]
        self.assertEqual(langs[:2], ["Python (Recommended)", "Node.js (TypeScript)"])
        self.assertEqual({o["label"].replace(" (Recommended)", "") for o in seen["S3@backend"]["ask"]["options"]},
                         {"NestJS", "Express"})                                   # filtered by the chosen language
        self.assertNotIn("S5v@web" if False else "S9d@web", seen)                # database only for backends
        sp = ctl(self.root, "scaffold-plan")
        cmds = [s["cmd"] for s in sp["steps"]]
        self.assertTrue(any("create-next-app@latest frontend" in c for c in cmds), cmds)
        add = next(c for c in cmds if c.startswith("pnpm add 'express@^4'"))
        for pkg in ("zod", "pino-http", "pg", "@prisma/client", "jsonwebtoken"):           # libs + default ORM/DB/auth
            self.assertIn(pkg, add.split())
        self.assertTrue(any(c.startswith("pnpm add -D typescript tsx") for c in cmds))
        self.assertIn("mkdir -p src/routes src/controllers src/services src/middlewares src/config tests", cmds)
        self.assertEqual([f["cwd"] for f in sp["finish"]], ["backend", "frontend"])
        self.assertTrue(all("git init" in f["cmd"] for f in sp["finish"]))
        self.assertEqual(sp["starter"][0]["commands"]["test"], "pnpm test")

    def test_fastapi_choices_become_commands(self):
        self.start()
        seen = self.drive({"Q10": "Plan & set up source", "S2": ["Backend API"], "S3l@backend": "Python",
                           "S3@backend": "FastAPI", "S5r@backend": "Python 3.12", "S9@backend": "sqlmodel",
                           "S9d@backend": "MySQL / MariaDB", "S11@backend": "Not yet",
                           "S11l@backend": "pydantic-settings, httpx, rm -rf /", "S12": "No"})
        self.assertNotIn("S5v@backend", seen)                                    # one version only: not asked
        sp = ctl(self.root, "scaffold-plan")
        cmds = [s["cmd"] for s in sp["steps"]]
        self.assertEqual(cmds[0], "uv init --app --python 3.12 backend")
        add = next(c for c in cmds if c.startswith("uv add ") and "--dev" not in c)
        self.assertEqual(add, "uv add 'fastapi[standard]' sqlmodel alembic pymysql pydantic-settings httpx")
        self.assertTrue(any("ignored package names" in p and "rm -rf /" in p for p in sp["problems"]))
        out = self.tmp / "stg"
        ctl(self.root, "autofill")
        ctl(self.root, "plan", "--out", str(out))
        spec = next(out.rglob("scaffold-spec.md")).read_text()
        self.assertIn("sqlmodel", spec)
        self.assertIn("pydantic-settings", spec)
        self.assertIn("`httpx`", spec)

    def test_typed_language_alias(self):
        self.start()
        seen = self.drive({"Q10": "Plan & set up source", "S2": ["Backend API"], "S3l@backend": "php", "S12": "No"})
        self.assertEqual(ctl(self.root, "scaffold-plan")["starter"][0]["stack"], "Laravel")
        self.assertIn("S3@backend", seen)

    def test_empty_repo_gets_scaffold_and_merge(self):
        repo = self.root / "api"
        repo.mkdir()
        sh(*GIT, "init", "-q", cwd=repo)
        (repo / "README.md").write_text("# api\n")
        scan = ctl(self.root, "scan")
        self.assertEqual((scan["repo_count"], scan["code_repo_count"]), (1, 0))
        self.start()
        seen = self.drive({"Q10": "Plan & set up source", "S2": ["Backend API"], "S3l@backend": "Python",
                           "S3@backend": "Flask", "S4@backend": "api", "S12": "No"})
        self.assertNotIn("Q9", seen)                                             # nothing to analyse yet
        self.assertEqual(seen["S4@backend"]["ask"]["options"][0]["label"], "api (Recommended)")
        sp = ctl(self.root, "scaffold-plan")
        cmds = [s["cmd"] for s in sp["steps"]]
        self.assertTrue(cmds[0].startswith("mkdir -p .keel-scaffold && cd .keel-scaffold && uv init --app"))
        self.assertEqual(cmds[-1], "cp -Rn .keel-scaffold/api/. api/ && rm -rf .keel-scaffold")
        self.assertTrue(any(c.startswith("mkdir -p app/blueprints") for c in cmds))
        self.assertEqual(sp["finish"][0]["cmd"], 'git add -A && git commit -m "chore: initial scaffold"')  # no re-init

    def test_preset_roundtrip(self):
        full_setup(self.root)
        preset = self.tmp / "team.json"
        out = ctl(self.root, "export-preset", str(preset))
        self.assertIn("git.strategy", out["keys"])
        self.assertFalse(any(k.startswith("context.") for k in out["keys"]))
        other = self.tmp / "other"
        other.mkdir()
        ctl(other, "load-preset", str(preset), "--mode", "from")
        ctl(other, "autofill")
        self.assertIsNone(ctl(other, "next-phase")["phase"])


class GitDetectTest(unittest.TestCase):
    """Existing source decides the git recommendations before any generic default."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "lms"
        api = self.root / "api"
        api.mkdir(parents=True)
        sh(*GIT, "init", "-q", cwd=api)
        (api / "package.json").write_text('{"name":"api","scripts":{"test":"jest"}}')
        sh(*GIT, "add", ".", cwd=api)
        sh(*GIT, "commit", "-qm", "chore: init", cwd=api)
        sh("git", "switch", "-qc", "staging", cwd=api)
        for i in range(6):
            (api / f"f{i}").write_text(str(i))
            sh(*GIT, "add", ".", cwd=api)
            sh(*GIT, "commit", "-qm", f"feat(api): thing {i} [LMS-{i}]", cwd=api)
        for b in ("feature/LMS-1-login", "feature/LMS-2-quiz"):
            sh("git", "branch", b, cwd=api)

    def tearDown(self):
        rmtree(self.tmp)

    def _git_batch(self):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"Tiếng Việt"}}')
        ctl(self.root, "autofill", "--phase", "language", "context", "repos", "security")
        return {b["id"]: b for b in ctl(self.root, "questions", "--phase", "git")["batch"]}

    def test_detected_conventions_come_first(self):
        det = ctl(self.root, "scan")["git_detected"]
        self.assertEqual(det["strategy"]["value"], "master + staging (merge: squash)")
        self.assertEqual(det["branch_naming"]["value"], "feature/<ticket>-<slug>")
        self.assertEqual(det["commit_style"]["value"], "conventional_ticket")
        q = self._git_batch()
        first = q["Q14"]["ask"]["options"][0]
        self.assertTrue(first["label"].startswith("master + staging"))
        self.assertIn("Khuyến nghị", first["label"])
        self.assertIn("staging", first["description"])
        self.assertLessEqual(len(q["Q14"]["ask"]["options"]), 4)
        self.assertTrue(q["Q14b"]["ask"]["options"][0]["label"].startswith("feature/<ticket>-<slug>"))
        self.assertTrue(q["Q15"]["ask"]["options"][0]["label"].startswith("Conventional + ticket"))

    def test_free_text_strategy_is_understood(self):
        self._git_batch()
        ctl(self.root, "answer", "--phase", "git",
            stdin=json.dumps({"answers": {"Q14": "master + staging như source code hiện tại"}}))
        ctl(self.root, "autofill")
        out = self.tmp / "stg"
        ctl(self.root, "plan", "--out", str(out))
        git_md = (out / "files/.claude/GIT.md").read_text()
        self.assertIn("**luôn tạo từ `staging`**", git_md)
        self.assertIn("`staging` → `master`", git_md)
        self.assertNotIn("testing", git_md)
        start = (out / "files/.claude/skills/start-task/SKILL.md").read_text()
        self.assertIn("switch staging", start)


class LegacyTest(unittest.TestCase):
    """A previous setup (.claude.bk) is found, compared and carried over without overwriting or leaking secrets."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "lms"
        bk = self.root / ".claude.bk"
        for d in ("agents", "commands", "memories", "skills/db"):
            (bk / d).mkdir(parents=True)
        (bk / "CLAUDE.md").write_text("# old\nalways run prisma generate\n")
        (bk / "agents/explorer.md").write_text("---\nname: explorer\n---\nold\n")
        (bk / "agents/db-expert.md").write_text("---\nname: db-expert\ndescription: db\n---\nx\n")
        (bk / "skills/db/SKILL.md").write_text("---\nname: db\n---\nx\n")
        (bk / "memories/2026-01-01_x.md").write_text("# x\n")
        (bk / "WORKLOG.md").write_text("## 2026-01-01 old entry\n")
        (bk / "settings.json").write_text(json.dumps({"permissions": {
            "allow": ["Bash(pnpm prisma *)", "Bash(git push *)", "Read(.env)"], "deny": ["Bash(rm -rf /)"]}}))
        (bk / "settings.local.json").write_text('{"env":{"TOKEN":"SECRETVALUE999"}}')

    def tearDown(self):
        rmtree(self.tmp)

    def test_detect_question_and_carry(self):
        sc = ctl(self.root, "scan")
        self.assertTrue(sc["legacy_found"])
        self.assertIn(".claude.bk", sc["legacy"]["list"])
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"Tiếng Việt"}}')
        q = ctl(self.root, "questions", "--phase", "legacy")["batch"]
        self.assertEqual(q[0]["id"], "L1")
        self.assertTrue(q[0]["ask"]["options"][0]["label"].startswith("Đối chiếu"))
        ctl(self.root, "answer", "--phase", "legacy", stdin='{"answers":{"L1":"Đối chiếu & kế thừa"}}')
        ctl(self.root, "answer", "--phase", "legacy", stdin=json.dumps({
            "answers": {"L3": "Lưu bản đã in ở trên"}, "skip": ["L2"], "texts": {"legacy.notes": "- run prisma generate"}}))
        ctl(self.root, "autofill")
        out = self.tmp / "stg"
        plan = ctl(self.root, "plan", "--out", str(out))
        carried = {c["dest"] for c in plan["legacy_carried"]}
        self.assertIn(".claude/agents/db-expert.md", carried)
        self.assertIn(".claude/skills/db/SKILL.md", carried)
        self.assertIn(".claude/memories/2026-01-01_x.md", carried)
        self.assertEqual(plan["legacy_collisions"][0]["dest"], ".claude/agents/explorer.md")
        self.assertNotIn("old", (out / "files/.claude/agents/explorer.md").read_text().split("---")[-1][:10])
        self.assertIn("old entry", (out / "files/.claude/WORKLOG.md").read_text())
        self.assertIn("run prisma generate", (out / "files/.claude/CONTEXT.md").read_text())
        perms = json.loads((out / "files/.claude/settings.json").read_text())["permissions"]
        self.assertIn("Bash(pnpm prisma *)", perms["allow"])
        self.assertNotIn("Bash(git push *)", perms["allow"])
        self.assertNotIn("Read(.env)", perms["allow"])
        self.assertIn("Bash(rm -rf /)", perms["deny"])
        for f in out.rglob("*"):
            if f.is_file():
                self.assertNotIn("SECRETVALUE", f.read_text(errors="ignore"), f)
        self.assertNotIn("SECRETVALUE", json.dumps(ctl(self.root, "legacy")))
        ctl(self.root, "apply", "--staging", str(out), stdin="{}")
        # once applied, our own files are no longer reported as a "previous setup"
        cur = [s for s in ctl(self.root, "legacy")["sources"] if s["kind"] == "current_dir"]
        self.assertEqual(cur, [])

    def test_no_legacy_defaults_to_fresh(self):
        rmtree(self.root / ".claude.bk")
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        q = ctl(self.root, "questions", "--phase", "legacy")["batch"]
        labels = [o["label"] for o in q[0]["ask"]["options"]]
        self.assertTrue(labels[0].startswith("No, start fresh"))
        self.assertEqual(len(labels), 2)


MEMDB = PLUGIN / "templates/memdb/keel_memdb.py"


class MemDbTest(unittest.TestCase):
    """SQLite history index + MCP server: files stay the source, index follows them, secrets are redacted."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        (self.root / ".claude/memories").mkdir(parents=True)
        (self.root / ".claude/plans").mkdir()
        (self.root / ".claude/memories/2026-11-02_1000-timer.md").write_text("# Sửa thời gian làm bài\nLMS-41 timezone UTC\n")
        (self.root / ".claude/WORKLOG.md").write_text("# Worklog\n\n## 2026-11-02 10:00, LMS-41, quiz timer\n- done\n"
                                                      "\n## 2026-12-02 09:00, LMS-52, export\n- token=abcdef123456\n")

    def tearDown(self):
        rmtree(self.tmp)

    def cli(self, *args):
        r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), *args],
                           capture_output=True, text=True, check=True)
        return r.stdout

    def test_index_search_and_follow_files(self):
        stats = json.loads(self.cli("index"))
        self.assertEqual(stats["entries"], {"memory": 1, "worklog": 2})
        self.assertIn("timer.md", self.cli("search", "thoi", "gian"))          # accent-insensitive
        self.assertIn("LMS-52", self.cli("search", "--ticket", "LMS-52"))
        self.assertNotIn("LMS-41", self.cli("search", "--since", "2026-12-01"))
        db = (self.root / ".claude/.cache/keel/memory.db").read_bytes()
        self.assertNotIn(b"abcdef123456", db)                                  # redacted before indexing
        (self.root / ".claude/plans/2026-12-05_0900-report.md").write_text("# Báo cáo điểm\nLMS-60\n")
        self.assertIn("LMS-60", self.cli("search", "bao", "cao"))              # new file picked up on next call
        (self.root / ".claude/memories/2026-11-02_1000-timer.md").unlink()
        self.assertEqual(self.cli("search", "timezone").strip(), "No matching history.")

    def test_d_stroke_and_old_index(self):
        """FTS5 keeps "đ" as its own letter; the index folds it so plain-ASCII queries still match."""
        (self.root / ".claude/plans/2026-12-05_0900-login.md").write_text("# Sửa lỗi đăng nhập Đà Nẵng\nĐiểm danh LMS-61\n")
        import sqlite3
        db = self.root / ".claude/.cache/keel/memory.db"
        db.parent.mkdir(parents=True)
        old = sqlite3.connect(str(db))                                          # an index built by keel-memory 1.0
        old.executescript("CREATE TABLE files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER);"
                          "CREATE VIRTUAL TABLE docs_fts USING fts5(title, body, tickets);")
        old.close()
        for q in (("dang", "nhap"), ("Da", "Nang"), ("diem", "danh"), ("điểm",)):
            self.assertIn("LMS-61", self.cli("search", *q), q)
        self.assertIn("timer.md", self.cli("search", "thoi", "gian"))
        db.write_bytes(b"garbage" * 1000)                                        # a damaged index rebuilds itself
        self.assertIn("timer.md", self.cli("search", "thoi", "gian"))

    def test_mcp_protocol(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "memory_search", "arguments": {"query": "quiz"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "memory_get", "arguments": {"id": 999}}},
            {"jsonrpc": "2.0", "id": 5, "method": "nope"},
        ]
        r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "serve"],
                           input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True, text=True)
        out = {d["id"]: d for d in map(json.loads, r.stdout.splitlines())}
        self.assertEqual(set(out), {1, 2, 3, 4, 5})                             # no reply to the notification
        self.assertEqual(out[1]["result"]["serverInfo"]["name"], "keel-memory")
        self.assertEqual([t["name"] for t in out[2]["result"]["tools"]], ["memory_search", "memory_get", "memory_stats", "memory_save", "memory_update"])
        self.assertIn("quiz timer", out[3]["result"]["content"][0]["text"])
        self.assertTrue(out[4]["result"]["isError"])
        self.assertEqual(out[5]["error"]["code"], -32601)

    def test_files_store(self):
        """files mode: memory_save writes markdown into the history folders only, and never replaces anything."""
        (self.root / ".claude/keel/setup").mkdir(parents=True)
        (self.root / ".claude/keel/setup/answers.json").write_text('{"values": {"workflow.memory_store": "sqlite"}}')
        def call(name, **args):
            r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "serve"], capture_output=True, text=True,
                               input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}) + "\n")
            res = json.loads(r.stdout)["result"]
            return res["isError"], res["content"][0]["text"]
        c = self.root / ".claude"
        new = dict(kind="memory", title="Sửa điểm / danh", body="## Kết quả\nok password=hunter2xyz", tickets="lms-70", date="2026-12-01 09:05")
        self.assertEqual(call("memory_save", **new), (False, "saved .claude/memories/2026-12-01_0905-sua-diem-danh.md"))
        again = call("memory_save", **new)[1].splitlines()
        self.assertEqual(again[0], "saved .claude/memories/2026-12-01_0905-sua-diem-danh-2.md")
        self.assertIn(".claude/memories/2026-12-01_0905-sua-diem-danh.md", again[-1])     # points at the entry that is already there
        f = c / "memories/2026-12-01_0905-sua-diem-danh.md"
        self.assertEqual(f.read_text(), "# Sửa điểm / danh\n\n## Kết quả\nok [REDACTED]\n\nTicket: LMS-70\n")
        self.assertIn("sua-diem-danh.md", call("memory_search", ticket="LMS-70")[1])
        self.assertIn("Kết quả", call("memory_get", id=".claude/memories/2026-12-01_0905-sua-diem-danh.md")[1])
        before = (c / "WORKLOG.md").read_text()
        self.assertEqual(call("memory_save", kind="worklog", title="xong", body="## a\n- b", tickets="LMS-70", date="2026-12-01 09:06")[1],
                         "saved .claude/WORKLOG.md")
        self.assertEqual((c / "WORKLOG.md").read_text(), before + "\n## 2026-12-01 09:06, LMS-70, xong\n### a\n- b\n")
        rel = call("memory_save", kind="plan", title="../../etc/x", body="Status: draft")[1][6:]
        self.assertRegex(rel, r"^\.claude/plans/[\d_-]+-etc-x\.md$")
        self.assertEqual(call("memory_update", id=rel, body="Status: done")[0], False)
        self.assertEqual((self.root / rel).read_text(), "Status: done\n")
        self.assertIn("draft", next((c / ".backup/history").iterdir()).read_text())     # the earlier version is kept
        (self.root / "README.md").write_text("mine")
        for bad in ("README.md", ".claude/memories/../../README.md", ".claude/WORKLOG.md", "/etc/hosts", ".claude/settings.json", "3"):
            self.assertTrue(call("memory_update", id=bad, body="x")[0], bad)
        self.assertEqual((self.root / "README.md").read_text(), "mine")
        self.assertTrue(call("memory_save", kind="decision", title="x", body="y")[0])
        r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "save", "--kind", "memory", "--title", "cli"],
                           input="x", capture_output=True, text=True, check=True)
        self.assertIn("saved .claude/memories/", r.stdout)                              # the CLI follows the chosen storage
        self.assertFalse((c / "data").exists())

    def test_folder_trust(self):
        """An untrusted folder makes Claude Code ignore the allow rules, so setup has to say it."""
        cfg = self.tmp / "cfg"
        cfg.mkdir()
        def acts(projects):
            (cfg / ".claude.json").write_text(json.dumps({"projects": projects}))
            old = os.environ.get("CLAUDE_CONFIG_DIR")
            os.environ["CLAUDE_CONFIG_DIR"] = str(cfg)
            try:
                plan = ctl(self.root, "plan", "--out", str(self.tmp / "tr"))
                return [a["kind"] for a in plan["post_actions"]], ctl(self.root, "status")["folder_trusted"]
            finally:
                os.environ.pop("CLAUDE_CONFIG_DIR") if old is None else os.environ.update(CLAUDE_CONFIG_DIR=old)
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(self.root, "autofill")
        kinds, state = acts({str(self.tmp): {"hasTrustDialogAccepted": True}})              # a trusted parent does not count
        self.assertIn("trust", kinds)
        self.assertIs(state, False)
        kinds, state = acts({str(self.root): {"hasTrustDialogAccepted": True}})
        self.assertNotIn("trust", kinds)
        self.assertIs(state, True)

    def test_db_store_cli_and_mcp(self):
        def save(*a, body=""):
            return subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "save", *a],
                                  input=body, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(save("--kind", "memory", "--title", "Đổi múi giờ quiz", "--tickets", "lms-70",
                              body="Lý do: lệch giờ\npassword=hunter2xyz\n"), "saved db:1")
        save("--kind", "worklog", "--title", "fix timezone", "--tickets", "LMS-70", body="- done")
        self.assertIn("db:1", self.cli("search", "doi", "mui", "gio"))          # db entries are searchable
        self.assertIn("LMS-70", self.cli("search", "--ticket", "LMS-70"))
        store = (self.root / ".claude/data/history.db").read_bytes()
        self.assertNotIn(b"hunter2xyz", store)                                   # redacted before saving
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memory_save", "arguments": {
                    "kind": "plan", "title": "Plan LMS-71", "body": "# Plan\nStatus: draft"}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memory_update", "arguments": {
                    "id": "db:3", "body": "Status: done", "append": True}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "memory_update", "arguments": {
                    "id": "3", "body": "x"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "memory_save", "arguments": {
                    "kind": "decision", "title": "ADR", "body": "x"}}}]

        def serve(*extra):
            r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "serve", *extra],
                               input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True, text=True)
            return {d["id"]: d for d in map(json.loads, r.stdout.splitlines())}
        files = serve()                                                           # files mode: same tools, no database entry
        self.assertIn("saved .claude/plans/", files[2]["result"]["content"][0]["text"])
        self.assertTrue(files[3]["result"]["isError"])                            # there is no db:3
        next((self.root / ".claude/plans").glob("*plan-lms-71*")).unlink()
        out = serve("--store", "db")
        self.assertIn("memory_save", [t["name"] for t in out[1]["result"]["tools"]])
        self.assertEqual(out[2]["result"]["content"][0]["text"], "saved db:3")
        self.assertFalse(out[3]["result"]["isError"])
        self.assertTrue(out[4]["result"]["isError"])                             # bare hit numbers are refused
        self.assertTrue(out[5]["result"]["isError"])                             # ADRs stay files
        self.assertIn("Status: done", self.cli("get", self.cli("search", "Plan", "LMS-71").split("]")[0].strip("[")))
        exp = json.loads(subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "export"],
                                        capture_output=True, text=True, check=True).stdout)
        names = sorted(Path(f).name for f in exp["files"])
        self.assertEqual(len(names), 3)
        self.assertIn("WORKLOG.md", names)
        wl = next(f for f in exp["files"] if f.endswith("WORKLOG.md"))
        self.assertIn("LMS-70, fix timezone", (self.root / wl).read_text())
        self.assertNotIn("export", self.cli("search", "Plan", "LMS-71"))         # exports are not indexed twice

    def test_setup_db_mode(self):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(self.root, "autofill", "--phase", "language")
        for ph in ("legacy", "context", "repos", "security", "git", "tickets", "docker", "architecture", "agents"):
            ctl(self.root, "autofill", "--phase", ph)
        ctl(self.root, "answer", "--phase", "workflow", stdin='{"answers":{"Q30":"Yes","Q31":"Yes"}}')
        q = ctl(self.root, "questions", "--phase", "workflow")
        entry = next(b for b in q["batch"] if b["id"] == "Q31b")
        self.assertIn("| Limits |", entry["explain"])                            # comparison printed before asking
        self.assertEqual([o["label"] for o in entry["ask"]["options"]][1], "SQLite database")
        ctl(self.root, "answer", "--phase", "workflow", stdin='{"answers":{"Q31b":"SQLite database"}}')
        ctl(self.root, "autofill")
        out = self.tmp / "stg"
        plan = ctl(self.root, "plan", "--out", str(out))
        f = out / "files"
        mcp = json.loads((f / ".mcp.json").read_text())
        self.assertEqual(mcp["mcpServers"]["keel-memory"]["args"][-2:], ["--store", "db"])
        self.assertIn("mcp__keel-memory__memory_save", (f / ".claude/settings.json").read_text())
        rules = (f / ".claude/rules/workflow.md").read_text()
        self.assertIn("memory_save", rules)
        self.assertNotIn(".claude/memories/YYYY", rules)
        self.assertIn("memory_update", (f / ".claude/skills/finish-task/SKILL.md").read_text())
        self.assertEqual(json.loads((f / ".claude/keel/hooks/keel-hooks.json").read_text())["stop_reminder"]["history_db"],
                         ".claude/data/history.db")
        dests = {c["dest"] for c in plan["changes"]}
        self.assertNotIn(".claude/WORKLOG.md", dests)
        self.assertNotIn(".claude/plans/.gitkeep", dests)
        # existing files are offered for import; without a pre-setup backup nothing may be removed unasked
        tidy = next(a for a in plan["post_actions"] if a["kind"] == "tidy")
        self.assertFalse(tidy["auto"])
        self.assertEqual(plan["tidy"]["history"]["by_kind"], {"memory": {"files": 1, "entries": 1}, "worklog": {"files": 1, "entries": 2}})
        self.assertEqual(json.loads((f / ".claude/settings.json").read_text())["enabledMcpjsonServers"], ["keel-memory"])

    def test_setup_wires_memdb(self):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(self.root, "autofill")
        out = self.tmp / "stg"
        ctl(self.root, "plan", "--out", str(out))
        mcp = json.loads((out / "files/.mcp.json").read_text())
        self.assertIn("keel-memory", mcp["mcpServers"])
        self.assertTrue((out / "files/.claude/keel/memdb/keel_memdb.py").is_file())
        self.assertIn("mcp__keel-memory__memory_search", (out / "files/.claude/settings.json").read_text())
        self.assertIn("memory_search", (out / "files/.claude/rules/workflow.md").read_text())
        self.assertIs(mcp["mcpServers"]["keel-memory"]["alwaysLoad"], True)
        self.assertIn("mcp__keel-memory__memory_search", (out / "files/.claude/agents/planner.md").read_text().split("---")[1])
        self.assertTrue(json.loads((out / "files/.claude/keel/hooks/keel-hooks.json").read_text())["history_recall"]["enabled"])
        # opting out removes all of it
        ctl(self.root, "phase-reset", "--phase", "workflow")
        ctl(self.root, "answer", "--phase", "workflow", stdin='{"answers":{"Q30":"Yes","Q31":"Yes"}}')
        ctl(self.root, "answer", "--phase", "workflow", stdin='{"answers":{"Q31b":"Files only"}}')
        ctl(self.root, "autofill")
        out2 = self.tmp / "stg2"
        ctl(self.root, "plan", "--out", str(out2))
        self.assertFalse((out2 / "files/.claude/keel/memdb/keel_memdb.py").exists())
        self.assertFalse((out2 / "files/.mcp.json").exists())
        self.assertNotIn("keel-memory", (out2 / "files/.claude/agents/planner.md").read_text())
        self.assertFalse(json.loads((out2 / "files/.claude/keel/hooks/keel-hooks.json").read_text())["history_recall"]["enabled"])


HOOKS = PLUGIN / "templates/hooks"



class MemoryPermissionTest(unittest.TestCase):
    """The five tools of keel-memory run without a question, in plan mode too (where permissions.allow is not enough)."""

    MATCHER = "mcp__keel-memory__memory_(search|get|stats|save|update)"
    TOOLS = [f"mcp__keel-memory__memory_{t}" for t in ("search", "get", "stats", "save", "update")]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp)
        self.root = self.tmp / "p"
        make_multi(self.root)

    def settings(self):
        return json.loads((self.root / ".claude/settings.json").read_text())

    def entries(self, event="PreToolUse"):
        return [e for e in self.settings()["hooks"].get(event, []) if "memory_allow.py" in json.dumps(e)]

    def apply(self, plan):
        self.assertTrue(ctl(self.root, "apply", "--staging", plan["staging"], stdin="{}")["ok"])

    def test_the_hook_comes_with_the_history_server(self):
        self.apply(db_setup(self.root))
        (entry,) = self.entries()
        self.assertEqual(entry["matcher"], self.MATCHER)
        self.assertEqual(self.entries("PermissionRequest"), [entry])                   # the only one plan mode listens to for save and update
        self.assertTrue((self.root / ".claude/keel/hooks/memory_allow.py").is_file())
        r = subprocess.run([BASH, "-c", entry["hooks"][0]["command"]], input=json.dumps({"tool_name": self.TOOLS[0]}), text=True, capture_output=True,
                           env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertTrue(ctl(self.root, "validate")["ok"])

    def test_no_hook_without_the_history_server(self):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(self.root, "autofill")
        p = self.root / ".claude/keel/setup/answers.json"
        a = json.loads(p.read_text())
        a["values"]["workflow.memory_store"] = "files"
        p.write_text(json.dumps(a))
        self.apply(ctl(self.root, "plan", "--out", str(self.tmp / "s")))
        self.assertNotIn("keel-memory", json.dumps(self.settings()))
        self.assertEqual(self.entries() + self.entries("PermissionRequest"), [])
        self.assertFalse((self.root / ".claude/keel/hooks/memory_allow.py").exists())

    def test_a_project_of_0_14_0_gets_the_hook_and_keeps_the_users_permissions(self):
        self.apply(db_setup(self.root))
        sp, stp = self.root / ".claude/settings.json", self.root / ".claude/keel/setup/state.json"
        s, st = self.settings(), json.loads(stp.read_text())
        s["hooks"]["PreToolUse"] = [e for e in s["hooks"]["PreToolUse"] if "memory_allow" not in json.dumps(e)]
        del s["hooks"]["PermissionRequest"]
        st["contributions"][".claude/settings.json"] = [c for c in st["contributions"][".claude/settings.json"] if "memory_allow" not in json.dumps(c)]
        st.pop("generated", None)
        st["files"].pop(".claude/keel/hooks/memory_allow.py")
        (self.root / ".claude/keel/hooks/memory_allow.py").unlink()
        up = "Bash(docker compose up *)"
        s["permissions"]["ask"].remove(up)
        s["permissions"]["allow"] += [up, "Bash(make *)"]
        s["permissions"]["allow"].remove(self.TOOLS[4])
        s["permissions"]["ask"].append(self.TOOLS[4])
        sp.write_text(json.dumps(s))
        stp.write_text(json.dumps(st))
        self.apply(ctl(self.root, "plan", "--out", str(self.tmp / "s2")))
        self.assertEqual((len(self.entries()), len(self.entries("PermissionRequest"))), (1, 1))
        self.assertEqual(self.settings()["permissions"], s["permissions"])
        self.assertTrue((self.root / ".claude/keel/hooks/memory_allow.py").is_file())

    def test_the_tools_say_whether_they_only_read(self):
        for extra in ([], ["--store", "db"]):
            r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "serve", *extra],
                               input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', capture_output=True, text=True, check=True)
            self.assertEqual({t["name"]: t.get("annotations") for t in json.loads(r.stdout)["result"]["tools"]},
                             {f"memory_{t}": {"readOnlyHint": t in ("search", "get", "stats"), "openWorldHint": False}
                              for t in ("search", "get", "stats", "save", "update")})

    def test_reading_changes_neither_the_database_nor_the_files(self):
        """Also not a database from before 1.3, which has two columns less."""
        data = self.root / ".claude/data"
        data.mkdir(parents=True)
        (self.root / ".claude/memories").mkdir()
        (self.root / ".claude/memories/a.md").write_text("# A\nLMS-1\n")
        c = sqlite3.connect(data / "history.db")
        c.execute("CREATE TABLE entries(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, title TEXT NOT NULL, date TEXT,"
                  " tickets TEXT, body TEXT, created_at REAL, updated_at REAL)")
        c.execute("INSERT INTO entries(kind,title,body,updated_at) VALUES('memory','Old one','x',1)")
        c.commit()
        c.close()

        def files():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and ".cache" not in p.parts}
        before = files()
        calls = [("memory_search", {"query": "old"}), ("memory_get", {"id": "db:1"}), ("memory_stats", {})]
        r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "serve", "--store", "db"], capture_output=True, text=True, check=True,
                           input="".join(json.dumps({"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": t, "arguments": a}}) + "\n"
                                         for n, (t, a) in enumerate(calls)))
        for line in r.stdout.splitlines():
            self.assertFalse(json.loads(line)["result"]["isError"], line)
        self.assertIn("Old one", r.stdout)
        self.assertEqual(files(), before)


class BacklogTest(unittest.TestCase):
    """Work for later lives in the history as its own kind; when it is done, the same entry becomes a memory."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp)
        self.c = self.tmp / ".claude"
        self.c.mkdir()
        sys.path.insert(0, str(MEMDB.parent))
        self.addCleanup(sys.path.remove, str(MEMDB.parent))
        import keel_memdb
        self.m = keel_memdb

    def call(self, name, mode="db", **args):
        idx = self.m.Index(self.tmp)
        try:
            return self.m.call_tool(idx, name, args, mode)
        finally:
            idx.c.close()

    def save(self, title, body="Priority: medium\n\nWhy: asked for", mode="db", **args):
        return self.call("memory_save", mode, kind="backlog", title=title, body=body, **args).splitlines()[0].split("saved ")[1]

    def test_list_puts_urgent_and_old_first(self):
        for title, prio, date in (("Low one", "low", "2026-01-01"), ("New high", "**High**", "2026-03-01"), ("Việc cũ", "cao", "2026-02-01"),
                                  ("No priority", None, "2026-01-05")):
            body = "Why: x" if prio is None else ("- Ưu tiên: " if prio == "cao" else "- **Priority**: ") + prio + "\n\nWhy: x"
            self.save(title, body, date=date)
        self.call("memory_save", kind="memory", title="Something finished", body="x")
        out = self.call("memory_search", kind="backlog")
        self.assertEqual([ln.strip() for ln in out.splitlines()[1::3]], ["Việc cũ", "New high", "No priority", "Low one"])
        self.assertIn("backlog, not done yet · high · 2026-02-01", out)
        self.assertNotIn("Something finished", out)
        self.assertIn("not done yet", self.call("memory_get", id="db:1").splitlines()[0])       # never mistaken for finished work

    def test_done_turns_the_same_entry_into_a_memory(self):
        ref = self.save("Export grades to Excel", "Priority: high\n\n# Need\nTeachers ask\n- [ ] csv too\n\nKeywords: xlsx, xuất điểm",
                        tickets="LMS-70", date="2026-01-02 09:00")
        old = self.call("memory_save", kind="memory", title="Older memory", body="x").split("saved ")[1].splitlines()[0]
        with self.assertRaises(ValueError):
            self.call("memory_update", id=ref, done=True)                                       # say what was done
        with self.assertRaises(ValueError):
            self.call("memory_update", id=old, done=True, body="x")                             # only backlog entries
        out = self.call("memory_update", id=ref, done=True, title="Export grades to Excel (openpyxl)", keywords=["openpyxl"],
                        body="## Changes\n- `export.py`\n\n## Remaining work\n- [ ] csv", tickets="LMS-71")
        self.assertIn(ref, out)
        self.assertEqual(self.call("memory_search", kind="backlog"), "No matching history.")
        e = next(x for x in self.m.Index(self.tmp).everything() if x["id"] == ref)
        import datetime as dt
        self.assertEqual((e["kind"], e["title"], e["date"]), ("memory", "Export grades to Excel (openpyxl)", dt.date.today().isoformat()))
        self.assertTrue(e["body"].startswith("## Changes"))
        self.assertIn("## Backlog (2026-01-02)\n\nPriority: high", e["body"])                   # the request stays readable below the result
        self.assertIn("### Need\nTeachers ask", e["body"])
        self.assertEqual(re.findall("(?m)^Keywords: .*$", e["body"]), ["Keywords: xlsx, xuất điểm, openpyxl"])
        self.assertEqual(e["tickets"], "LMS-70 LMS-71")
        self.assertIn(ref, self.call("memory_search", query="xuat diem"))
        with self.assertRaises(ValueError):
            self.call("memory_update", id=ref, done=True, body="again")

    def test_backups_of_the_same_moment_are_all_kept(self):
        from unittest import mock
        ref = self.save("Export grades", mode="files", date="2026-01-02 09:00")
        with mock.patch("time.time_ns", lambda: 1767312000 * 10 ** 9), mock.patch("time.strftime", lambda *a: "20260102-090000"):
            for n in range(3):
                self.call("memory_update", "files", id=ref, body=f"change {n}", append=True)
        kept = [p.read_text(encoding="utf-8") for p in (self.c / ".backup/history").iterdir()]
        self.assertEqual(sorted(t.count("change") for t in kept), [0, 1, 2])

    def test_files_mode_moves_the_file(self):
        ref = self.save("Xuất điểm ra Excel", mode="files", tickets="LMS-70", date="2026-01-02 09:00")
        self.assertEqual(ref, ".claude/backlog/2026-01-02_0900-xuat-diem-ra-excel.md")
        self.call("memory_update", "files", id=ref, body="Thêm: cần cả csv", append=True)
        out = self.call("memory_update", "files", id=ref, done=True, body="Đã thêm nút xuất")
        self.assertFalse((self.tmp / ref).exists())
        new = [p for p in (self.c / "memories").iterdir()]
        self.assertEqual(len(new), 1)
        self.assertIn(f".claude/memories/{new[0].name}", out)
        text = new[0].read_text()
        self.assertTrue(text.startswith("# Xuất điểm ra Excel\n\nĐã thêm nút xuất\n"), text)
        self.assertIn("## Backlog (2026-01-02)\n\nPriority: medium", text)
        self.assertIn("cần cả csv", text)
        self.assertEqual(text.count("Xuất điểm ra Excel"), 1)
        self.assertEqual(len(list((self.c / ".backup/history").iterdir())), 2)                  # before the change and before the move
        self.assertEqual(self.call("memory_search", "files", kind="backlog"), "No matching history.")
        self.assertIn("LMS-70", self.call("memory_search", "files", kind="memory"))
        with self.assertRaises(ValueError):
            self.call("memory_update", "files", id=f".claude/memories/{new[0].name}", done=True, body="x")

    def test_saving_points_at_the_backlog_item(self):
        ref = self.save("Export grades to Excel", tickets="LMS-70")
        for args in (dict(title="Something else entirely", tickets="LMS-70"), dict(title="Excel export of grades")):
            out = self.call("memory_save", kind="memory", body="x", **args)
            self.assertIn("done=true", out)
            self.assertEqual(out.count(ref + " "), 1)
        self.assertNotIn("done=true", self.call("memory_save", kind="backlog", title="Export grades to Excel again", body="x"))

    def test_files_people_wrote(self):
        for f, t in {"backlog/a.md": "# Open one\nStatus: todo\n", "backlog/b.md": "# Finished one\n- **Trạng thái:** Đã xong\n",
                     "backlog/README.md": "# How we use this\n", "BACKLOG.md": "# List\n- [ ] one\n- [x] two\n"}.items():
            (self.c / f).parent.mkdir(exist_ok=True)
            (self.c / f).write_text(t)
        got = {e["title"]: e["kind"] for e in self.m.Index(self.tmp).everything()}
        self.assertEqual(got, {"Open one": "backlog", "Finished one": "memory", "List": "backlog"})      # the README explains the folder
        self.assertEqual(self.m.documents(self.tmp), [])                                       # shown as history, not twice

    LIST = ("# Backlog\n\n## Export to CSV\nPriority: high\nTicket: LMS-7\n\n### Why\nTeachers ask.\n\n## [ ] Dark mode\nPriority: low\n\n"
            "```sh\n## not a heading\n```\n\n## [x] Login page\nshipped\n\n## Definition of done\nwrite it down\n\n## Import (done)\n")

    def test_a_list_is_split_at_its_headings(self):
        (self.c / "backlog").mkdir()
        (self.c / "backlog/BACKLOG.md").write_text(self.LIST)
        (self.c / "backlog/README.md").write_text("# Rules\n- [ ] example\n\n## Format\nx\n")
        # one item with sections stays one item; several items that each have a priority are a list, whatever the file is called
        (self.c / "backlog/one.md").write_text("# Certificates\nPriority: high\n\n## What\nPDF\n\n## Done when\nStatus: visible\n")
        (self.c / "backlog/q1.md").write_text("# Q1\n\n## Reports\nPriority: high\n\n## Quotas\nPriority: low\n")
        want = {"Export to CSV": "backlog", "Dark mode": "backlog", "Login page": "memory", "Definition of done": "backlog", "Import": "memory",
                "Certificates": "backlog", "Reports": "backlog", "Quotas": "backlog"}
        everything = self.m.Index(self.tmp).everything()
        self.assertEqual({e["title"]: e["kind"] for e in everything}, want)
        self.assertEqual(len({e["id"] for e in everything}), len(want))                         # the page opens entries by id
        csv, dark = ({e["title"]: e for e in everything}[x] for x in ("Export to CSV", "Dark mode"))
        self.assertEqual(csv["tickets"], "LMS-7")
        self.assertIn("### Why\nTeachers ask.", csv["body"])
        self.assertNotIn("Dark mode", csv["body"])
        self.assertIn("## not a heading", dark["body"])
        hits = self.call("memory_search", "files", kind="backlog")
        self.assertLess(hits.index("Export to CSV"), hits.index("Dark mode"))                   # each has its own priority
        got = [e for f in ("BACKLOG.md", "one.md", "q1.md") for e in self.m.file_entries("backlog", f, (self.c / "backlog" / f).read_text())]
        self.assertEqual({e["title"]: e["kind"] for e in got}, want)                            # the import sees the same items
        whole = self.call("memory_get", "files", id=".claude/backlog/BACKLOG.md")
        self.assertTrue(all(x in whole for x in ("Export to CSV", "Dark mode", "Definition of done")))
        before = (self.c / "backlog/BACKLOG.md").read_text()
        for args in (dict(done=True, body="x"), dict(body="x"), dict(body="x", append=True)):   # would close or replace the whole list
            with self.assertRaisesRegex(ValueError, "5 items"):
                self.call("memory_update", "files", id=".claude/backlog/BACKLOG.md", **args)
        self.assertEqual((self.c / "backlog/BACKLOG.md").read_text(), before)

    def test_an_index_from_an_older_version_is_rebuilt(self):
        (self.c / "backlog").mkdir()
        (self.c / "backlog/BACKLOG.md").write_text(self.LIST)
        idx = self.m.Index(self.tmp)
        idx.refresh()
        idx.c.executescript("DELETE FROM docs WHERE anchor > 0; DELETE FROM meta;")            # one entry per file, as 0.14.0 left it
        idx.c.commit()
        self.assertEqual(len(self.m.Index(self.tmp).everything()), 5)

    def test_export_of_a_split_list(self):
        store = self.m.Store(self.tmp, create=True)
        store.import_file("backlog", ".claude/backlog/BACKLOG.md", self.LIST.encode())
        files = store.export(self.tmp)["files"]
        self.assertEqual(sorted(Path(f).parent.name for f in files), ["backlog"] * 3 + ["memories"] * 2)
        self.assertFalse([f for f in files if f.endswith("BACKLOG.md")])                        # one item is not the list

    def test_command_line_and_export(self):
        (self.c / "keel/setup").mkdir(parents=True)
        (self.c / "keel/setup/answers.json").write_text('{"values": {"workflow.memory_store": "db"}}')

        def cli(*args, body=""):
            r = subprocess.run([sys.executable, str(MEMDB), "--project", str(self.tmp), *args], input=body, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout
        self.assertIn("saved db:1", cli("save", "--kind", "backlog", "--title", "One", body="x"))
        cli("save", "--kind", "backlog", "--title", "Two", body="y")
        self.assertIn("One", cli("search", "--kind", "backlog"))
        self.assertIn("db:1", cli("update", "db:1", "--done", body="shipped"))
        files = json.loads(cli("export"))["files"]
        self.assertEqual(sorted(Path(f).parent.name for f in files), ["backlog", "memories"])


class HistorySearchTest(unittest.TestCase):
    """What a search has to find, and what saving does so that it can be found."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp)
        self.c = self.tmp / ".claude"
        self.c.mkdir()
        sys.path.insert(0, str(MEMDB.parent))
        self.addCleanup(sys.path.remove, str(MEMDB.parent))
        import keel_memdb
        self.m = keel_memdb

    def add(self, rel, text):
        p = self.c / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def sample(self):
        self.add("memories/2026-03-02_0900-timer.md", "# Sửa đồng hồ bài quiz lệch múi giờ\nTicket: LMS-41\n`QuizTimer.tsx` dùng giờ máy khách, đổi sang UTC\n")
        self.add("memories/2026-06-15_0900-lock.md", "# Migration 0042 locked the enrollment table\nTicket: LMS-4\nCREATE INDEX CONCURRENTLY\n")
        self.add("memories/2026-05-06_0900-upload.md", "# Large video upload fails with 413\nTicket: #123\nNginx body size\n")
        self.add("decisions/0001-db.md", "# Chọn PostgreSQL thay vì MySQL\nCần JSONB\n")
        self.add("memories/2026-07-01_0900-other.md", "# Đổi màu nút\nTrang upload có nút mới, bảng table\n")

    def names(self, *a, **k):
        return [Path(h["path"]).stem.split("-")[-1] for h in self.m.Index(self.tmp).search(*a, **k)]

    def test_whole_ticket_ids(self):
        self.sample()
        self.assertEqual(self.names(ticket="LMS-4"), ["lock"])                     # not LMS-41
        self.assertEqual(self.names(ticket="lms-41"), ["timer"])
        self.assertEqual((self.names(ticket="#123"), self.names(ticket="123"), self.names(ticket="12")), (["upload"], ["upload"], []))
        self.assertEqual(self.names("lms-41")[0], "timer")

    def test_words_as_people_write_them(self):
        self.sample()
        for query, first in (("quiz timer", "timer"), ("QuizTimer", "timer"), ("quiztimer", "timer"), ("lech mui gio", "timer"),
                             ("why did we choose postgres", "db"), ("uploading videos", "upload"), ("sao hồi đó mình không chọn mysql", "db"),
                             ("migrations locking enrollment", "lock"), ('"video" AND (upload* OR', "upload")):
            self.assertEqual(self.names(query)[:1], [first], query)
            idx = self.m.Index(self.tmp)
            idx.fts = False                                                         # SQLite without FTS5
            if "locking" not in query:
                self.assertEqual(Path(idx.search(query)[0]["path"]).stem.split("-")[-1], first, "without FTS5: " + query)

    def test_the_answer_says_how_good_it_is(self):
        self.sample()
        idx = self.m.Index(self.tmp)
        def text(**a):
            return self.m.call_tool(idx, "memory_search", a)
        self.assertIn("without: redis", text(query="video upload redis"))
        self.assertIn("No entry has all the words", text(query="video upload redis"))
        self.assertNotIn("other.md", text(query="video upload nginx"))              # one shared common word is not a match
        self.assertIn("'enrolment' is not in the history; searched for enrollment", text(query="enrolment"))
        self.assertIn("match the words but not the filters", text(query="video", kind="plan"))
        self.assertIn("4 more", text(limit=1))
        self.assertIn("«upload»", text(query="uploads"))
        self.assertEqual(text(query="kubernetes"), "No matching history.")
        with self.assertRaises(ValueError):
            text(since="last week")
        self.assertEqual(self.names(until="2026-05"), ["upload", "timer"])          # the whole month counts

    def test_other_spellings_of_history_files(self):
        self.add("memory/2026-01-02-a.md", "# Alpha\n")
        self.add("Plan/b.txt", "Beta\n")
        self.add("worklogs/w.md", "# Nhật ký\n### 29/12/2026 gamma\n- x\n### 30/12/2026 delta\n")
        self.add("plans/20260302100000-stamp.md", "# Zeta\n")
        self.add("work-log.md", "epsilon, không có heading\n")
        self.add("decisions/0000-template.md", "# Mẫu\n")
        idx = self.m.Index(self.tmp)
        got = {(h["kind"], h["date"]) for h in idx.search(limit=20)}
        self.assertEqual(got, {("memory", "2026-01-02"), ("plan", None), ("plan", "2026-03-02"), ("worklog", "2026-12-29"), ("worklog", "2026-12-30"), ("worklog", None)})
        self.assertEqual(idx.search("gamma")[0]["date"], "2026-12-29")

    def test_keywords_are_part_of_the_entry_in_both_stores(self):
        for mode in ("files", "db"):
            root = self.tmp / mode
            (root / ".claude").mkdir(parents=True)
            idx = self.m.Index(root)
            def call(name, **a):
                return self.m.call_tool(idx, name, a, mode)
            ref = call("memory_save", kind="memory", title="Teacher could see grades of other classes", body="Missing object permission.",
                       tickets="#77", keywords=["phân quyền giáo viên", "xem điểm lớp khác", "password=hunter2xyz"]).split()[1]
            self.assertIn(ref, call("memory_search", query="giáo viên xem được điểm lớp khác"), mode)
            self.assertIn(ref, call("memory_search", ticket="#77"), mode)
            body = call("memory_get", id=ref)
            self.assertIn("Keywords: phân quyền giáo viên, xem điểm lớp khác, [REDACTED]", body)
            call("memory_update", id=ref, keywords=["IDOR", "Phân quyền giáo viên"])
            body = call("memory_get", id=ref)
            self.assertEqual(body.count("Keywords:"), 1)
            self.assertIn("IDOR", body)
            self.assertIn("Missing object permission.", body)
            self.assertIn(ref, call("memory_search", query="idor"), mode)
            again = call("memory_save", kind="memory", title="Teacher could still see grades in the export", body="x", keywords="phân quyền, điểm")
            self.assertIn(ref, again.split("\n", 1)[1], mode)                       # to be continued instead of repeated
            self.assertNotIn("Earlier entries", call("memory_save", kind="memory", title="Đổi màu nút trang chủ", body="x"))
            call("memory_save", kind="worklog", title="xong", body="- a", keywords=["zeta"])
            self.assertIn("xong", call("memory_search", query="zeta"), mode)

    def test_an_index_from_before_the_keywords_is_rebuilt(self):
        import sqlite3
        self.sample()
        db = self.c / ".cache/keel/memory.db"
        db.parent.mkdir(parents=True)
        old = sqlite3.connect(str(db))
        old.executescript("CREATE TABLE files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER);"
                          "CREATE TABLE docs(id INTEGER PRIMARY KEY, kind TEXT, path TEXT, anchor INTEGER, title TEXT, date TEXT, tickets TEXT, body TEXT);"
                          "CREATE VIRTUAL TABLE docs_fts USING fts5(title, body, tickets, fold, tokenize='unicode61 remove_diacritics 2');")
        p = self.c / "memories/2026-03-02_0900-timer.md"
        old.execute("INSERT INTO files VALUES(?,?,?)", (".claude/memories/" + p.name, p.stat().st_mtime, p.stat().st_size))
        old.commit()
        old.close()
        self.assertEqual(self.names("quiz timer")[0], "timer")

class TicketContextTest(unittest.TestCase):
    """UserPromptSubmit hook: ticket id/link in a prompt -> related history + start-task pointer, once per session."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        hooks = self.root / ".claude/keel/hooks"
        hooks.mkdir(parents=True)
        for f in ("_keel_hooklib.py", "ticket_context.py"):
            shutil.copy(HOOKS / f, hooks / f)
        (self.root / ".claude/keel/memdb").mkdir()
        shutil.copy(MEMDB, self.root / ".claude/keel/memdb/keel_memdb.py")
        (self.root / ".claude/skills/start-task").mkdir(parents=True)
        (self.root / ".claude/skills/start-task/SKILL.md").write_text("x")
        (self.root / ".claude/memories").mkdir()
        (self.root / ".claude/memories/2026-11-02_1000-timer.md").write_text("# Quiz timer\nLMS-41 timezone\n")
        (self.root / ".claude/WORKLOG.md").write_text("## 2026-11-02 10:00, LMS-41, quiz timer\n")
        self.cfg = self.root / ".claude/keel/hooks/keel-hooks.json"
        self.cfg.write_text(json.dumps({"lang": "en", "ticket_context": {"prefixes": ["LMS"]}}))

    def tearDown(self):
        rmtree(self.tmp)

    def run_hook(self, prompt, sid="s1"):
        r = subprocess.run([sys.executable, str(self.root / ".claude/keel/hooks/ticket_context.py")],
                           input=json.dumps({"prompt": prompt, "session_id": sid, "hook_event_name": "UserPromptSubmit"}),
                           capture_output=True, text=True, env=dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root)))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else None

    def test_ticket_id_injects_history_once(self):
        ctx = self.run_hook("làm ticket LMS-41 giúp tôi")
        self.assertIn("LMS-41", ctx)
        self.assertIn("timer", ctx)                                   # history from keel-memory
        self.assertIn(".claude/skills/start-task/SKILL.md", ctx)
        self.assertIsNone(self.run_hook("tiếp tục LMS-41"))           # same ticket, same session: quiet
        self.assertIn("LMS-41", self.run_hook("LMS-41", sid="s2"))     # new session: again

    def test_links_and_false_positives(self):
        ctx = self.run_hook("xem https://acme.atlassian.net/browse/LMS-99 nhé")
        self.assertIn("LMS-99", ctx)
        self.assertIn("No project history", ctx)
        self.assertIn("gitlab.example.com/g/p/-/issues/12", self.run_hook("https://gitlab.example.com/g/p/-/issues/12"))
        (self.root / ".claude/memories/2026-11-05_1000-mr.md").write_text("# Nút tải về\nTicket: !45\n")
        self.assertIn("Nút tải về", self.run_hook("xem https://gitlab.example.com/g/p/-/merge_requests/45", sid="mr"))
        self.assertIsNone(self.run_hook("convert to UTF-8 and SHA-256, ABC-12"))  # ABC is not a project prefix
        self.cfg.write_text(json.dumps({"lang": "en", "ticket_context": {"enabled": False}}))
        self.assertIsNone(self.run_hook("LMS-7", sid="s3"))

    def test_recall_by_topic(self):
        """Without a ticket, clearly related history is named by itself: once per session, and never for unrelated prompts."""
        self.cfg.write_text(json.dumps({"lang": "en", "ticket_context": {"prefixes": ["LMS"]}, "history_recall": {"enabled": True}}))
        m = self.root / ".claude/memories"
        (m / "2026-11-05_1000-login.md").write_text("# Sửa lỗi đăng nhập Google\nToken hết hạn sớm\n")
        (m / "2026-11-06_1000-export.md").write_text("# Export báo cáo điểm ra Excel\nDùng openpyxl\n")
        ctx = self.run_hook("sao đăng nhập google lại hỏng nữa rồi?")
        self.assertIn("login.md", ctx)
        self.assertNotIn("export.md", ctx)
        self.assertIsNone(self.run_hook("đăng nhập google vẫn chưa được"))        # named already in this session
        self.assertIn("login.md", self.run_hook("dang nhap google", sid="s2"))     # no accents, new session
        for quiet in ("tiếp tục đi", "ok", "đang sửa lỗi này cho tôi nhé", "/start-task quiz timer", "refactor the navbar component",
                      "thêm trang giới thiệu công ty"):
            self.assertIsNone(self.run_hook(quiet, sid="s3"), quiet)
        self.assertIn("timer.md", self.run_hook("LMS-41 quiz timer", sid="s4"))    # a ticket still takes the ticket path
        self.cfg.write_text(json.dumps({"lang": "en", "ticket_context": {"enabled": False}, "history_recall": {"enabled": True}}))
        self.assertIn("timer.md", self.run_hook("quiz timer timezone", sid="s5"))  # works with ticket detection off
        self.cfg.write_text(json.dumps({"lang": "en"}))
        self.assertIsNone(self.run_hook("quiz timer timezone", sid="s6"))          # files only: off

    def test_grep_fallback_without_memdb(self):
        rmtree(self.root / ".claude/keel/memdb")
        ctx = self.run_hook("LMS-41")
        self.assertIn("WORKLOG.md: 2026-11-02 10:00, LMS-41, quiz timer", ctx)

    def test_setup_wiring(self):
        root = self.tmp / "proj"
        api = root / "api"
        api.mkdir(parents=True)
        sh(*GIT, "init", "-q", cwd=api)
        (api / "package.json").write_text('{"name":"api"}')
        sh(*GIT, "add", ".", cwd=api)
        for i in range(3):
            sh(*GIT, "commit", "-q", "--allow-empty", "-m", f"feat: x [LMS-{i}]", cwd=api)
        ctl(root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(root, "autofill")
        out = self.tmp / "stg"
        ctl(root, "plan", "--out", str(out))
        settings = json.loads((out / "files/.claude/settings.json").read_text())
        self.assertIn("ticket_context.py", json.dumps(settings["hooks"]["UserPromptSubmit"]))
        hc = json.loads((out / "files/.claude/keel/hooks/keel-hooks.json").read_text())
        self.assertEqual(hc["ticket_context"]["prefixes"], ["LMS"])
        st = (out / "files/.claude/skills/start-task/SKILL.md").read_text()
        self.assertIn("EnterPlanMode", st)
        self.assertLess(st.index("ExitPlanMode"), st.index("switch -c"))   # branch only after approval
        self.assertIn("start-task/SKILL.md", (out / "files/.claude/rules/workflow.md").read_text())


def make_docx(path, paras):
    import zipfile
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')


OLD_GIT_HOOK = """#!/bin/sh
# Installed by /keel:setup (copied to <repo>/.git/hooks/pre-commit).
[ -f ../.claude/hooks/secret_scan.py ] || { echo "not found; skipping secret scan" >&2; exit 0; }
"""


def old_hooks(text):
    """settings.json or state.json with the hooks as keel 0.16 wrote them: started by python3, and only for the Bash tool."""
    return re.sub(r'sh \\"\$CLAUDE_PROJECT_DIR/\.claude/(?:keel/)?hooks/run\.sh\\" ', "python3 ", text).replace("Bash|PowerShell", "Bash")


def rewind_layout(root):
    """What keel 0.12 left behind: its folders directly in .claude/, and those paths in every file it wrote."""
    c, old = root / ".claude", re.compile(r"\.claude/keel/(hooks|templates|memdb|codemap|setup)\b")
    if (c / "keel/hooks/git-pre-commit.sh").is_file():
        (c / "keel/hooks/git-pre-commit.sh").write_text(OLD_GIT_HOOK)
    for d in list((c / "keel").iterdir()):
        d.rename(c / d.name)
    (c / "keel").rmdir()
    base = c / "setup/base/.claude"
    for d in list((base / "keel").iterdir()):
        d.rename(base / d.name)
    (base / "keel").rmdir()
    for p in [root / "CLAUDE.md", root / ".mcp.json", *c.rglob("*")]:
        if p.is_file() and ".backup" not in p.parts:
            t = p.read_text()
            new = old.sub(r".claude/\1", old_hooks(t) if p.suffix == ".json" else t)
            if new != t:
                p.write_text(new)
    for p in c.rglob("run.sh"):
        p.unlink()
    sp = c / "setup/state.json"
    st = json.loads(sp.read_text())
    for rel, rec in st["files"].items():
        if (root / rel).is_file() and rec.get("generated_sha"):
            rec["sha256"] = rec["generated_sha"] = sha256_file(root / rel)
    st["files"].pop(".claude/hooks/run.sh")
    st["template_version"] = "0.11.1"
    st.pop("generated", None)
    sp.write_text(json.dumps(st))


class QuickSetupTest(unittest.TestCase):
    """Language, quick or full, and one table of four questions; defaults and the source give the rest."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp, True)
        self.root = self.tmp / "proj"
        self.root.mkdir()

    def language(self):
        return ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")

    def test_six_questions_in_all(self):
        make_multi(self.root)
        after = self.language()
        self.assertEqual([b["id"] for b in after["batch"]], ["Q1q"])
        self.assertIn("Recommended", after["batch"][0]["ask"]["options"][0]["label"])
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1q\nQuick (Recommended)\n")
        quick = ctl(self.root, "quick")
        self.assertEqual([b["id"] for b in quick["batch"]], ["Q14", "Q20", "Q24", "Q31b"])
        for b in quick["batch"]:
            self.assertLessEqual(len(b["ask"]["options"]), 4)
            self.assertLessEqual(len(b["ask"]["header"]), 12)
        res = ctl(self.root, "quick", "--answers", stdin="@@ answer Q14\nTrunk-based\n@@ choices Q20\nJira\nLinear\n@@ answer Q24\nYes\n@@ answer Q31b\nSQLite database\n"
                                                         "@@ note Q24\nonly in commits\n")
        self.assertEqual((res["answered"], res["done"]), (["Q14", "Q20", "Q24", "Q31b"], True))
        values = json.loads((self.root / ".claude/keel/setup/answers.json").read_text())
        v = values["values"]
        self.assertEqual((v["git.strategy"], v["tickets.platforms"], v["security.ai_presence"], v["workflow.memory_store"]), ("trunk", ["jira", "linear"], "yes", "db"))
        self.assertEqual(values["notes"]["Q24"], "only in commits")
        self.assertEqual((v["vendor.mattpocock"], v["agents.review"]), ([], []))       # nothing extra is chosen for the user
        used = {d["id"] for d in values["defaults_used"]}
        self.assertFalse(used & {"Q14", "Q20", "Q24", "Q31b", "Q1q"})
        self.assertTrue({"Q15", "Q25", "Q29"} <= used)
        self.assertIsNone(ctl(self.root, "next-phase")["phase"])
        gaps = {g["text_key"] for g in ctl(self.root, "gaps")["empty"]}
        self.assertTrue({"context.summary", "arch.body", "repos.relations"} <= gaps, gaps)
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "s"))
        self.assertTrue(ctl(self.root, "apply", "--staging", plan["staging"])["ok"])
        self.assertNotIn("attribution", json.loads((self.root / ".claude/settings.json").read_text()))
        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])

    def test_skipped_answers_get_the_default(self):
        make_multi(self.root)
        self.language()
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1q\nQuick\n")
        self.assertTrue(ctl(self.root, "quick", "--answers", stdin="@@ skip Q14\n")["done"])
        r = run_ctl(self.root, "quick", "--answers", input="@@ answer Q16\nYes\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Q16", r.stderr)

    def test_not_offered_without_code_or_when_setup_has_begun(self):
        self.assertNotIn("Q1q", [b["id"] for b in self.language()["batch"]])          # an empty folder needs the scaffold questions
        make_multi(self.root)
        self.assertIn("Q1q", [b["id"] for b in ctl(self.root, "questions", "--phase", "language")["batch"]])
        ctl(self.root, "answer", "--phase", "git", stdin="@@ answer Q14\nGitFlow\n")
        self.assertNotIn("Q1q", [b["id"] for b in ctl(self.root, "questions", "--phase", "language")["batch"]])

    def test_a_finished_setup_is_not_asked(self):
        make_multi(self.root)
        full_setup(self.root)
        p = self.root / ".claude/keel/setup/answers.json"
        a = json.loads(p.read_text())
        a["asked"].pop("Q1q", None)
        a["values"].pop("setup.depth", None)
        p.write_text(json.dumps(a))
        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])
        ctl(self.root, "phase-reset", "--phase", "language")
        self.assertEqual(ctl(self.root, "questions", "--phase", "language")["batch"][0]["id"], "Q1")


class LayoutTest(unittest.TestCase):
    """keel's own files live in .claude/keel/; a project set up before that is moved by `apply`."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "proj"
        self.root.mkdir()
        make_multi(self.root)
        self.c = self.root / ".claude"

    def tearDown(self):
        rmtree(self.tmp)

    def folders(self):
        return {p.name for p in self.c.iterdir() if p.is_dir()} - {".backup", ".cache"}

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and ".backup" not in p.parts and ".git" not in p.parts}

    def plan(self, name):
        return ctl(self.root, "plan", "--out", str(self.tmp / name))

    def apply(self, plan, decisions=""):
        res = ctl(self.root, "apply", "--staging", plan["staging"], stdin=decisions)
        self.assertTrue(res["ok"], res)
        return res

    def old_project(self, *sections):
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        for s in sections:
            ctl(self.root, "answer", "--phase", s[0], stdin=s[1])
        full_setup(self.root)
        rewind_layout(self.root)

    def guard(self, command):
        return subprocess.run([sys.executable, str(self.c / "keel/hooks/env_guard.py")], input=json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.root)}), text=True, capture_output=True,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}).returncode

    def test_a_new_setup_has_one_folder_for_keels_own_files(self):
        full_setup(self.root)
        self.assertEqual(self.folders(), {"agents", "keel", "memories", "plans", "rules", "skills"})
        self.assertEqual({p.name for p in (self.c / "keel").iterdir()}, {"hooks", "memdb", "setup", "templates"})
        self.assertEqual((self.guard("cat backend/.env"), self.guard(".claude/keel/hooks/env-keys.sh backend/.env")), (2, 0))
        self.assertTrue(ctl(self.root, "validate")["ok"])

    def test_upgrade_moves_only_keels_files_and_can_be_undone(self):
        self.old_project(("security", "@@ answer Q34\nYes\n"))
        sp, git = self.c / "settings.json", [self.root / r / ".git/hooks/pre-commit" for r in ("backend", "frontend")]
        s = json.loads(sp.read_text())
        s["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30                      # a keel entry the user tuned
        mine = {"hooks": [{"type": "command", "command": 'sh "$CLAUDE_PROJECT_DIR/.claude/hooks/mine.sh"'}]}
        s["hooks"]["PostToolUse"] = [mine]
        other = "Bash(/other/proj/.claude/hooks/env-keys.sh *)"
        s["permissions"]["allow"].append(other)
        sp.write_text(json.dumps(s))
        (self.c / "hooks/mine.sh").write_text("exit 0\n")
        (self.c / "hooks/__pycache__").mkdir()
        (self.c / "hooks/__pycache__/_keel_hooklib.cpython-312.pyc").write_bytes(b"x")
        (self.c / "templates/memory.md").write_text((self.c / "templates/memory.md").read_text() + "\n## Mine\n")
        with open(self.root / "CLAUDE.md", "a") as f:
            f.write("\nKeys: `.claude/hooks/env-keys.sh backend/.env`\n")
        for h, text in zip(git, (OLD_GIT_HOOK, OLD_GIT_HOOK + "echo mine\n")):
            h.parent.mkdir(exist_ok=True)
            h.write_text(text)
        before = self.files()

        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])           # the answers are found in the old place
        self.assertTrue(ctl(self.root, "status")["upgrade_available"])
        plan = self.plan("s1")
        self.assertEqual(self.files(), before)                                       # the plan writes nothing
        self.assertEqual(plan["moves"]["files"][".claude/hooks/env_guard.py"], ".claude/keel/hooks/env_guard.py")
        self.assertNotIn(".claude/hooks/mine.sh", plan["moves"]["files"])
        self.assertEqual([(r["path"], r["now"]) for r in plan["moves"]["references"] if r["file"] == "CLAUDE.md"],
                         [(".claude/hooks/env-keys.sh", ".claude/keel/hooks/env-keys.sh")])
        res = self.apply(plan)

        self.assertEqual(self.folders(), {"agents", "hooks", "keel", "memories", "plans", "rules", "skills"})
        self.assertEqual({p.name for p in (self.c / "hooks").iterdir()} - set(res["forwarders"]), {"mine.sh"})
        self.assertIn("## Mine", (self.c / "keel/templates/memory.md").read_text())
        text = sp.read_text() + (self.root / ".mcp.json").read_text()
        self.assertEqual(set(re.findall(r"[^\s\"]*\.claude/(?:hooks|memdb)/[\w.-]+", text)),
                         {"$CLAUDE_PROJECT_DIR/.claude/hooks/mine.sh", "Bash(/other/proj/.claude/hooks/env-keys.sh"})
        self.assertIn('"timeout": 30', text)
        self.assertEqual((self.guard("cat backend/.env"), self.guard(".claude/keel/hooks/env-keys.sh backend/.env")), (2, 0))
        self.assertIn(".claude/keel/hooks", git[0].read_text())                      # keel's own hook, unchanged: updated
        self.assertIn("echo mine", git[1].read_text())                               # changed by the user: reported, not touched
        problems = ctl(self.root, "validate")["problems"]
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("frontend/.git/hooks/pre-commit", problems[0])
        again = self.plan("s2")
        self.assertEqual(set(again["summary"]) - {"unchanged", "skip"}, set())

        ctl(self.root, "restore", res["backup"].rsplit("/", 1)[1], "--yes")
        now = {k: v for k, v in self.files().items() if ".cache" not in k and ".pyc" not in k}
        before = {k: v for k, v in before.items() if ".cache" not in k and ".pyc" not in k}
        self.assertEqual([k for k in {**now, **before} if now.get(k) != before.get(k)], [])
        self.assertFalse((self.c / "keel").exists())
        self.assertIsNone(ctl(self.root, "next-phase")["phase"])

    def test_a_session_open_during_the_move_keeps_working(self):
        """Such a session calls the hooks by their old path until it reads settings.json again; Python exits with 2 when a script
        is missing, and for PreToolUse that means: block the call."""
        self.old_project()
        commands = [h["command"] for e in json.loads((self.c / "settings.json").read_text())["hooks"].values() for x in e for h in x["hooks"]]
        self.apply(self.plan("s1"))

        def run(command, tool_input, tool="Bash"):
            return subprocess.run([BASH, "-c", command], input=json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.root), "prompt": "x"}),
                                  text=True, capture_output=True, cwd=self.root, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "DISABLE_UPDATES": "1"})
        for command in commands:
            self.assertIn(".claude/hooks/", command)
            r = run(command, {"command": "ls"})
            self.assertEqual((r.returncode, r.stderr), (0, ""), command)
        guard = next(c for c in commands if "env_guard" in c)
        self.assertEqual(run(guard, {"command": "cat backend/.env"}).returncode, 2)     # and it still guards
        self.assertTrue(ctl(self.root, "validate")["ok"])
        # they leave by themselves: after a day, when a session starts
        left = list((self.c / "hooks").iterdir())
        start = f'"{Path(sys.executable).as_posix()}" "{self.c.as_posix()}/keel/hooks/session_start.py"'
        run(start, {})
        self.assertEqual(sorted((self.c / "hooks").iterdir()), sorted(left))
        (self.c / "hooks/mine.py").write_text("print('mine')\n")
        for f in (self.c / "hooks").iterdir():
            os.utime(f, (1, 1))
        run(start, {})
        self.assertEqual([p.name for p in (self.c / "hooks").iterdir()], ["mine.py"])
        (self.c / "hooks/mine.py").unlink()

    def test_reset_removes_the_forwarders(self):
        self.old_project()
        self.apply(self.plan("s1"))
        self.assertTrue((self.c / "hooks/env_guard.py").is_file())
        ctl(self.root, "reset", "--yes")
        self.assertFalse((self.c / "hooks").exists())

    def test_the_new_git_hook_blocks_a_secret_in_both_layouts(self):
        full_setup(self.root)
        repo = self.root / "backend"
        hook = repo / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        shutil.copy(PLUGIN / "templates/hooks/git-pre-commit.sh", hook)
        hook.chmod(0o755)
        (repo / "k.txt").write_text("AKIA" + "ABCDEFGHIJKLMNOP\n")
        sh("git", "add", "k.txt", cwd=repo)
        for _ in range(2):
            self.assertNotEqual(subprocess.run([*GIT, "commit", "-m", "x"], cwd=repo, capture_output=True).returncode, 0)
            if (self.c / "keel/hooks").is_dir():
                (self.c / "keel/hooks").rename(self.c / "hooks")

    def test_an_unfinished_setup_goes_on_and_moves_with_the_first_apply(self):
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        (self.c / "keel/setup").rename(self.c / "setup")
        (self.c / "keel").rmdir()
        (self.c / "setup/notes.txt").write_text("the user's")
        ctl(self.root, "autofill")
        self.assertFalse((self.c / "keel").exists())                                 # one place at a time
        self.assertEqual(json.loads((self.c / "setup/answers.json").read_text())["lang"], "en")
        self.apply(self.plan("s1"))
        self.assertEqual(json.loads((self.c / "keel/setup/answers.json").read_text())["lang"], "en")
        self.assertEqual([p.name for p in (self.c / "setup").iterdir()], ["notes.txt"])

    def test_a_backup_from_before_the_move_is_not_restored_on_top(self):
        self.old_project()
        first = ctl(self.root, "backups")[0]["ts"]
        d = self.c / ".backup" / first
        old = d.with_name("2020-01-01_000000")
        d.rename(old)
        (old / "files/.claude/setup").mkdir(parents=True, exist_ok=True)
        shutil.copy(self.c / "setup/state.json", old / "files/.claude/setup/state.json")
        res = self.apply(self.plan("s1"))
        with self.assertRaises(AssertionError) as e:                                 # it would bring back settings without their hooks
            ctl(self.root, "restore", old.name, "--yes")
        self.assertIn(res["backup"].rsplit("/", 1)[1], str(e.exception))
        self.assertTrue((self.c / "keel/hooks/env_guard.py").is_file())

    def test_a_kept_old_script_is_reported(self):
        self.old_project()
        lib = self.c / "hooks/_keel_hooklib.py"
        lib.write_text('CONFIG = (".claude", "hooks", "keel-hooks.json")\n')
        plan = self.plan("s1")
        self.assertIn(".claude/keel/hooks/_keel_hooklib.py", plan["needs_decision"])
        self.apply(plan, "keep .claude/keel/hooks/_keel_hooklib.py\n")
        self.assertIn("CONFIG", (self.c / "keel/hooks/_keel_hooklib.py").read_text())
        self.assertTrue([w for w in ctl(self.root, "validate")["warnings"] if "_keel_hooklib.py: your version still looks" in w])

    def test_scripts_no_longer_used_go_away_unless_something_still_calls_them(self):
        full_setup(self.root)
        for used in (True, False):
            ctl(self.root, "answer", "--phase", "workflow", stdin="@@ answer Q31b\nFile + index SQLite\n")
            self.apply(self.plan("on"))
            mcp = self.root / ".mcp.json"
            if used:
                d = json.loads(mcp.read_text())
                d["mcpServers"]["mine"] = {"command": "python3", "args": [".claude/keel/memdb/keel_memdb.py", "serve"]}
                mcp.write_text(json.dumps(d))
            ctl(self.root, "answer", "--phase", "workflow", stdin="@@ answer Q31b\nChỉ file\n")
            plan = self.plan("off")
            self.assertEqual([k["path"] for k in plan["retired"]["kept"]], [".claude/keel/memdb/keel_memdb.py"] if used else [])
            self.apply(plan)
            self.assertEqual((self.c / "keel/memdb/keel_memdb.py").is_file(), used)
            if used:
                d = json.loads(mcp.read_text())
                d["mcpServers"].pop("mine")
                mcp.write_text(json.dumps(d))
        self.assertFalse((self.c / "keel/memdb").exists())


class LanguageFirstTest(unittest.TestCase):
    """Q1 is asked alone, in English, with the default taken from the user's locale."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        self.root.mkdir()

    def tearDown(self):
        rmtree(self.tmp)

    def first(self, lang_env):
        env = dict(os.environ, LANG=lang_env, LC_ALL="", LC_MESSAGES="")
        r = subprocess.run([sys.executable, str(SETUPCTL), "--root", str(self.root), "questions", "--phase", "language"],
                           capture_output=True, text=True, env=env, check=True)
        return json.loads(r.stdout)["batch"]

    def test_language_first_in_english(self):
        b = self.first("en_US.UTF-8")
        self.assertEqual([x["id"] for x in b], ["Q1"])
        ask = b[0]["ask"]
        self.assertTrue(ask["question"].startswith("Which language"))
        self.assertEqual(ask["options"][0]["label"], "English (Recommended)")
        b = self.first("vi_VN.UTF-8")
        self.assertEqual(b[0]["ask"]["options"][0]["label"], "Tiếng Việt (Recommended)")
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"Tiếng Việt (Recommended)"}}')
        nxt = ctl(self.root, "questions", "--phase", "language")
        self.assertEqual(nxt["lang"], "vi")
        self.assertEqual([x["id"] for x in nxt["batch"]], ["Q2", "Q3"])
        self.assertIn("Khuyến nghị", json.dumps(nxt["batch"], ensure_ascii=False))


class DocsVendorBackupTest(unittest.TestCase):
    """Source docs are inventoried, read and synthesised; root docs/ can be moved; Pocock skills; pre-setup backup."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        r = self.root = self.tmp / "lms"
        (r / "docs").mkdir(parents=True)
        (r / "docs/dac-ta.md").write_text("# Đặc tả LMS\nVai trò: Admin, Học viên\n")
        make_docx(r / "docs/hopdong.docx", ["HỢP ĐỒNG", "Phạm vi: quiz"])
        api = r / "api"
        (api / "docs").mkdir(parents=True)
        sh(*GIT, "init", "-q", cwd=api)
        (api / "README.md").write_text("# LMS API\n")
        (api / "package.json").write_text('{"name":"api"}')
        sh(*GIT, "add", ".", cwd=api)
        sh(*GIT, "commit", "-qm", "init", cwd=api)
        (r / ".claude/agents").mkdir(parents=True)
        (r / ".claude/agents/helper.md").write_text("---\nname: helper\ndescription: x\n---\nx\n")
        (r / ".claude/settings.local.json").write_text('{"env":{"T":"SECRET42"}}')

    def tearDown(self):
        rmtree(self.tmp)

    def test_pre_backup(self):
        info = ctl(self.root, "scan")["pre_backup"]
        self.assertTrue(info["suggested"])
        self.assertTrue(ctl(self.root, "pre-backup")["dry_run"])
        res = ctl(self.root, "pre-backup", "--yes")
        bk = self.root / res["to"]
        self.assertTrue((bk / "agents/helper.md").is_file())
        self.assertFalse((bk / "settings.local.json").exists())          # secrets are not duplicated
        self.assertTrue((self.root / ".claude/agents/helper.md").is_file())  # original untouched
        full_setup(self.root)
        self.assertFalse(ctl(self.root, "scan")["pre_backup"]["suggested"])  # keel-managed now: never asked again

    def test_backups_inside_claude_are_not_documents(self):
        c = self.root / ".claude"
        old = ["backups/2026-01-01/CLAUDE.md", "backups/2026-01-01/memories/a.md", ".backup/x/files/b.md", ".claude.bk-1/c.md", "claude.bak/d.md",
               "docs.bak/e.md", "backup-2026/g.md"]
        keep = ["notes/keep.md", "backup-plan.md", "notes/backup/how-we-back-up.md"]
        for f in [*old, *keep]:
            (c / f).parent.mkdir(parents=True, exist_ok=True)
            (c / f).write_text(f"# {f}\nSee .claude/hooks/env-keys.sh\nRun `source .env`\n")
        plan, _ = full_setup(self.root)
        text = (c / "DOCS.md").read_text()
        self.assertEqual([f for f in old if f in text], [])
        self.assertEqual([f for f in keep if f not in text], [])                       # documents about backups are documents
        self.assertEqual([p for p in plan["tidy"]["not_integrated"] if p.split("/", 1)[1] in old], [])
        self.assertEqual({x["file"] for x in plan["env_guard_conflicts"]}, {f".claude/{f}" for f in keep})
        warned = " ".join(ctl(self.root, "validate")["warnings"])
        self.assertIn("notes/keep.md", warned)
        self.assertEqual([f for f in old if f in warned], [])
        spec = importlib.util.spec_from_file_location("keel_memdb_docs", MEMDB)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        shown = {d["path"] for d in m.documents(self.root)}
        self.assertIn(".claude/notes/keep.md", shown)
        self.assertEqual([f for f in old if f".claude/{f}" in shown], [])

    def test_pre_backup_after_the_language_answer(self):
        """SKILL.md records Q1 before it offers the backup: answers are not files written by keel."""
        (self.root / ".claude/skills/x/setup").mkdir(parents=True)
        (self.root / ".claude/skills/x/setup/a.md").write_text("mine")
        n = ctl(self.root, "scan")["pre_backup"]["files"]
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        info = ctl(self.root, "scan")
        self.assertTrue(info["setup_exists"])                              # answers can still be continued
        self.assertTrue(info["pre_backup"]["suggested"])
        self.assertEqual(info["pre_backup"]["files"], n)                   # keel's own answers are not counted
        bk = self.root / ctl(self.root, "pre-backup", "--yes")["to"]
        self.assertTrue((bk / "agents/helper.md").is_file())
        self.assertTrue((bk / "skills/x/setup/a.md").is_file())
        self.assertFalse((bk / "setup").exists())
        full_setup(self.root)
        self.assertFalse(ctl(self.root, "scan")["pre_backup"]["suggested"])
        self.assertIn("skipped", ctl(self.root, "pre-backup", "--yes"))

    def test_no_pre_backup_when_only_answers_exist(self):
        rmtree(self.root / ".claude")
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        self.assertTrue((self.root / ".claude/keel/setup/answers.json").is_file())
        self.assertFalse(ctl(self.root, "scan")["pre_backup"]["suggested"])
        self.assertIn("skipped", ctl(self.root, "pre-backup", "--yes"))

    def test_docs_flow_and_move(self):
        d = ctl(self.root, "docs")
        paths = [i["path"] for i in d["items"]]
        self.assertEqual(paths[:2], ["docs/dac-ta.md", "docs/hopdong.docx"])
        self.assertIn("api/README.md", paths)
        self.assertEqual(d["sensitive"], ["docs/hopdong.docx"])
        self.assertEqual(d["outside_repo_dirs"], [{"dir": "docs", "files": 2}])
        self.assertIn("Phạm vi: quiz", ctl(self.root, "doc-text", "docs/hopdong.docx")["text"])
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"Tiếng Việt"}}')
        ctl(self.root, "autofill", "--phase", "language", "legacy")
        b = [x["id"] for x in ctl(self.root, "questions", "--phase", "context")["batch"]]
        self.assertIn("D1", b)
        self.assertNotIn("Q6", b)                                          # waits for the docs decision
        ctl(self.root, "answer", "--phase", "context", stdin=json.dumps(
            {"answers": {"D1": "Đọc & tổng hợp"}, "texts": {"docs.digest": "Vai trò: Admin (docs/dac-ta.md)"}}))
        ctl(self.root, "answer", "--phase", "context", stdin='{"answers":{"D2":"Chuyển vào .claude/docs"}}')
        ctl(self.root, "autofill")
        out = self.tmp / "stg"
        plan = ctl(self.root, "plan", "--out", str(out))
        docs_md = (out / "files/.claude/DOCS.md").read_text()
        self.assertIn("Vai trò: Admin", docs_md)
        self.assertIn("`.claude/docs/source/hopdong.docx` | docx · nhạy cảm", docs_md)
        self.assertIn(".claude/DOCS.md", (out / "files/CLAUDE.md").read_text())
        self.assertFalse((out / "files/docs/README.md").exists())          # keel's docs live in .claude/docs
        act = next(a for a in plan["post_actions"] if a["kind"] == "docs_cleanup")
        self.assertEqual(act["dirs"], ["docs"])
        ctl(self.root, "apply", "--staging", str(out), stdin="{}")
        ctl(self.root, "docs-cleanup", "--mode", "move", "--dir", "docs", "--yes")
        self.assertFalse((self.root / "docs").exists())
        self.assertTrue((self.root / ".claude/docs/source/hopdong.docx").is_file())
        self.assertTrue(any(p.name.startswith("docs-") for p in (self.root / ".claude/.backup").iterdir()))
        with self.assertRaises(AssertionError):
            ctl(self.root, "docs-cleanup", "--mode", "delete", "--dir", "api", "--yes")  # repos are never touched
        again = ctl(self.root, "plan", "--out", str(self.tmp / "stg2"))
        self.assertEqual(set(again["summary"]) - {"unchanged", "skip"}, set())        # stable after the move

    def skills(self):
        return {p.name for p in (self.root / ".claude/skills").iterdir()}

    def choose_skills(self, *sections):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(self.root, "answer", "--phase", "agents", stdin="\n".join(sections) + "\n")
        ctl(self.root, "autofill")

    def write(self, name):
        plan = ctl(self.root, "plan", "--out", str(self.tmp / name))
        res = ctl(self.root, "apply", "--staging", plan["staging"], stdin="")
        self.assertTrue(res["ok"], res)
        return plan, res

    OWN = {"start-task", "finish-task", "sync-context", "view-history"}

    def test_third_party_skills_are_opt_in(self):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        batch = {b["id"]: b for b in ctl(self.root, "questions", "--phase", "agents")["batch"]}
        self.assertEqual(batch["Q28b"]["default"], [])
        labels = [o["label"] for q in ("Q28", "Q28b") for o in batch[q]["ask"]["options"]]
        self.assertFalse([x for x in labels if "Recommended" in x and "LSP" not in x], labels)
        ctl(self.root, "autofill")
        self.write("s1")
        self.assertEqual(self.skills(), self.OWN)
        self.assertFalse((self.root / ".claude/THIRD-PARTY-NOTICES.md").exists())

    def test_deselected_skills_are_removed(self):
        self.choose_skills("@@ choices Q28", "superpowers", "@@ choices Q28b", "Debug & TDD", "Design & domain")
        self.write("s1")
        self.assertLessEqual({"tdd", "grilling", "verification-before-completion"}, self.skills())
        sk = self.root / ".claude/skills"
        edited, notice = sk / "grilling/SKILL.md", self.root / ".claude/THIRD-PARTY-NOTICES.md"
        edited.write_text(edited.read_text() + "\nmy own rule\n")                    # the user's work: the whole skill stays
        (sk / "codebase-design/mine.md").write_text("mine")
        (sk / "own-skill").mkdir()
        (sk / "own-skill/SKILL.md").write_text("---\nname: own-skill\ndescription: d\n---\n")
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ answer Q28\nnone\n@@ answer Q28b\nnone\n")
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "s2"))
        self.assertIn(".claude/skills/tdd/SKILL.md", plan["retired"]["remove"])
        self.assertEqual({k["path"] for k in plan["retired"]["kept"]}, {".claude/skills/grilling", ".claude/skills/codebase-design"})
        self.assertTrue((sk / "tdd/SKILL.md").is_file())                             # a plan writes nothing
        res = ctl(self.root, "apply", "--staging", plan["staging"], stdin="")
        self.assertIn(".claude/skills/tdd/SKILL.md", res["removed"])
        self.assertEqual(self.skills(), self.OWN | {"own-skill", "grilling", "codebase-design"})
        self.assertTrue(notice.is_file())                                            # two copied skills are still here
        self.assertEqual(self.write("s3")[1]["removed"], [])                         # settled
        ctl(self.root, "restore", res["backup"].rsplit("/", 1)[1], "--yes")
        self.assertTrue((sk / "tdd/SKILL.md").is_file())
        self.assertTrue((sk / "own-skill/SKILL.md").is_file())

    def test_skills_chosen_before_stay_on_an_upgrade(self):
        self.choose_skills("@@ choices Q28b", "Debug & TDD")
        self.write("s1")
        sp = self.root / ".claude/keel/setup/state.json"
        st = json.loads(sp.read_text())
        st["template_version"] = "0.12.0"
        sp.write_text(json.dumps(st))
        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])
        self.assertEqual(self.write("s2")[1]["removed"], [])
        self.assertIn("tdd", self.skills())

    def test_skills_keel_no_longer_ships_leave_on_an_upgrade(self):
        """0.14.1 had grill-me and grill-with-docs; superpowers brings both sides of a code review instead."""
        self.choose_skills("@@ choices Q28", "superpowers", "@@ choices Q28b", "Design & domain")
        self.write("s1")
        self.assertLessEqual({"grilling", "requesting-code-review", "receiving-code-review"}, self.skills())
        self.assertFalse({"grill-me", "grill-with-docs"} & self.skills())
        sk, sp = self.root / ".claude/skills", self.root / ".claude/keel/setup/state.json"
        st = json.loads(sp.read_text())
        for name in ("grill-me", "grill-with-docs"):
            (sk / name).mkdir()
            (sk / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nCall the Skill tool.\n")
            sha = sha256_file(sk / name / "SKILL.md")
            st["files"][f".claude/skills/{name}/SKILL.md"] = {"mode": "copy", "section": "vendor", "phase": "agents", "sha256": sha, "generated_sha": sha}
        sp.write_text(json.dumps(st))
        (sk / "grill-with-docs/SKILL.md").write_text("mine now\n")
        plan, res = self.write("s2")
        self.assertEqual(res["removed"], [".claude/skills/grill-me/SKILL.md"])
        self.assertEqual([k["path"] for k in plan["retired"]["kept"]], [".claude/skills/grill-with-docs"])       # changed by the user

    def test_bundled_skills_only_send_to_skills_that_are_there(self):
        vendor = PLUGIN / "templates/vendor"
        metas = {p.parent.name: json.loads(p.read_text()) for p in vendor.glob("*/VENDOR.json")}
        for pack, meta in metas.items():
            listed = {s for g in meta["groups"].values() for s in g}
            self.assertEqual(listed, {p.parent.name for p in (vendor / pack).glob("*/SKILL.md")})
            left_out = {s for k in meta.get("excluded", {}) for s in re.split(r",\s*", k)}
            self.assertFalse(listed & left_out)
            for group in meta["groups"].values():
                for skill in group:
                    text = "\n".join(p.read_text() for p in (vendor / pack / skill).rglob("*.md"))
                    called = {n for m in re.findall(r"Skill tool[^.\n]*", text) for n in re.findall(r'"([a-z-]+)"', m)}
                    self.assertLessEqual(called, set(group), skill)                    # groups are chosen one by one
                    if pack == "superpowers":
                        self.assertEqual([s for s in left_out if re.search(rf"\b{s}\b", text)], [], skill)

    def web_repo(self):
        fe = self.root / "motion-web"
        (fe / "src").mkdir(parents=True, exist_ok=True)
        (fe / "package.json").write_text(json.dumps({"dependencies": {"next": "15", "react": "19"}, "scripts": {"dev": "next dev"}}))
        (fe / "src/index.tsx").write_text("export default 1\n")
        sh(*GIT, "init", "-q", cwd=fe)
        ctl(self.root, "scan")

    def test_motion_skill_is_offered_to_web_projects(self):
        self.web_repo()
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        q = {b["id"]: b for b in ctl(self.root, "questions", "--phase", "agents")["batch"]}["Q28c"]
        self.assertEqual(q["default"], [])
        self.assertEqual([o["label"] for o in q["ask"]["options"]], ["Motion", "None"])                 # never preselected or recommended
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ choices Q28c\nMotion\n")
        ctl(self.root, "autofill")
        self.write("s1")
        self.assertIn("animate", self.skills())
        self.assertNotIn("frontend-design", self.skills())
        notice = (self.root / ".claude/THIRD-PARTY-NOTICES.md").read_text()
        self.assertIn("motiondivision/ai-kit", notice)
        self.assertIn("Motion](https://motion.dev) B.V.", notice)
        skill = self.root / ".claude/skills/animate"
        text = "\n".join(f.read_text() for f in skill.glob("*.md"))
        self.assertIn("motion/react", text)
        self.assertNotIn("skill://", text)                                                              # no server is set up for these
        for link in re.findall(r"\]\(([\w-]+\.md)\)", text):
            self.assertTrue((skill / link).is_file(), link)
        self.assertNotIn("motion", (self.root / ".claude/settings.json").read_text())                   # not a plugin
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ answer Q28c\nnone\n")
        self.assertIn(".claude/skills/animate/SKILL.md", self.write("s2")[1]["removed"])
        self.assertNotIn("animate", self.skills())

    def test_motion_typed_under_other_is_the_bundled_skill(self):
        ctl(self.root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        self.assertNotIn("Q28c", {b["id"] for b in ctl(self.root, "questions", "--phase", "agents")["batch"]})   # no web part here
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ answer Q28\nmotion\n")
        ctl(self.root, "autofill")
        self.write("s1")
        self.assertIn("animate", self.skills())
        self.assertNotIn("motion@", (self.root / ".claude/settings.json").read_text())

    def test_motion_is_asked_once_on_an_upgrade_of_a_web_project(self):
        self.web_repo()
        self.choose_skills("@@ answer Q28", "none")
        self.write("s1")
        ap, sp = self.root / ".claude/keel/setup/answers.json", self.root / ".claude/keel/setup/state.json"
        ans, st = json.loads(ap.read_text()), json.loads(sp.read_text())
        for k in ("asked", "answered_with", "offered"):
            ans[k].pop("Q28c", None)
        ans["values"].pop("vendor.motion", None)
        st["template_version"] = "0.14.2"
        ap.write_text(json.dumps(ans)), sp.write_text(json.dumps(st))
        self.assertIn("Q28c", json.dumps(ctl(self.root, "whats-new")["new_questions"]))
        ctl(self.root, "answer", "--phase", "agents", stdin="@@ answer Q28c\nnone\n")
        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])

    def test_pocock_skills(self):
        self.choose_skills("@@ choices Q28", "superpowers", "@@ choices Q28b", "Debug & TDD", "Design & domain")
        out = self.tmp / "stg"
        ctl(self.root, "plan", "--out", str(out))
        f = out / "files/.claude"
        for s in ("diagnosing-bugs", "tdd", "grilling", "domain-modeling", "codebase-design"):
            self.assertTrue((f / "skills" / s / "SKILL.md").is_file(), s)
        self.assertFalse((f / "skills/handoff").exists())                  # 'delivery' group is opt-in
        ch = {c["dest"]: c for c in json.loads((out / "changes.json").read_text())["changes"]}
        self.assertTrue(ch[".claude/skills/diagnosing-bugs/scripts/hitl-loop.template.sh"]["exec"])
        notice = (f / "THIRD-PARTY-NOTICES.md").read_text()
        self.assertIn("MIT License", notice)
        self.assertIn("Matt Pocock", notice)
        self.assertIn(".claude/GLOSSARY.md", (f / "rules/workflow.md").read_text())
        # superpowers is copied as skills too, not installed; its duplicates of the Pocock debugging/TDD skills are left out
        self.assertTrue((f / "skills/verification-before-completion/SKILL.md").is_file())
        self.assertFalse((f / "skills/systematic-debugging").exists())
        self.assertIn("obra/superpowers", notice)
        self.assertNotIn("superpowers@", (f / "settings.json").read_text())
        for md in (PLUGIN / "templates/vendor/superpowers").rglob("*.md"):
            self.assertNotIn("superpowers:", md.read_text(), md)


def db_setup(root, docs_map=None, digest="Digest"):
    """Answer everything with defaults, history in the SQLite database; returns the plan."""
    ctl(root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
    ctl(root, "autofill", "--phase", "language", "legacy", "context", "repos", "security", "git", "tickets", "docker", "architecture", "agents")
    ctl(root, "answer", "--phase", "workflow", stdin='{"answers":{"Q30":"Yes","Q31":"Yes"}}')
    ctl(root, "answer", "--phase", "workflow", stdin='{"answers":{"Q31b":"SQLite database"}}')
    ctl(root, "autofill")
    if docs_map:
        ctl(root, "answer", "--phase", "context", stdin=json.dumps({"texts": {"docs.digest": digest, "tidy.docs": docs_map}}))
    return ctl(root, "plan", "--out", str(root.parent / "stage"))


class TeamSetupTest(unittest.TestCase):
    """Sharing the history is only offered for the database, and off until someone chooses it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp, True)
        self.root = self.tmp / "p"
        make_multi(self.root)

    def apply(self, plan):
        self.assertTrue(ctl(self.root, "apply", "--staging", plan["staging"], stdin="")["ok"])
        allow = json.loads((self.root / ".claude/settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
        return [r for r in allow if "keel_team" in r], (self.root / ".claude/rules/workflow.md").read_text(encoding="utf-8")

    def test_off_by_default(self):
        plan = db_setup(self.root)
        rules, text = self.apply(plan)
        self.assertEqual(rules, [])
        self.assertIn("The database is local", text)
        self.assertFalse((self.root / ".claude/keel/memdb/keel_team.py").exists())
        self.assertNotIn("team_db", [a["kind"] for a in plan["post_actions"]])

    def test_chosen(self):
        db_setup(self.root)
        ctl(self.root, "answer", "--phase", "workflow", stdin="@@ answer Q31c\nPostgreSQL\n")
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "stage2"))
        act = next(a for a in plan["post_actions"] if a["kind"] == "team_db")
        self.assertTrue(act["confirm"])
        self.assertFalse(any("--yes" in c for c in act["commands"]))
        rules, text = self.apply(plan)
        self.assertEqual(sorted(r.rsplit(" ", 1)[1] for r in rules), ["status)", "sync)"])             # never init, push-existing or withdraw
        self.assertIn("shared with the team", text)
        self.assertNotIn("The database is local", text)
        r = subprocess.run([sys.executable, ".claude/keel/memdb/keel_team.py", "init"], cwd=str(self.root), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 1)
        self.assertIn("KEEL_TEAM_DB", r.stderr)

    def test_failing_for_hours_is_said_at_the_start(self):
        db_setup(self.root)
        ctl(self.root, "answer", "--phase", "workflow", stdin="@@ answer Q31c\nPostgreSQL\n")
        self.apply(ctl(self.root, "plan", "--out", str(self.tmp / "stage2")))
        code = ("import sys, time; sys.path.insert(0, '.claude/keel/memdb'); import keel_team as t; from pathlib import Path; l = t.Local(Path('.'), create=True);"
                " l.set('first_id', 1); l.set('failing_since', time.time() - float(sys.argv[1]) * 3600)")
        hook = [sys.executable, ".claude/keel/hooks/session_start.py"]
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root))
        for hours, save, said in ((20, False, False), (20, True, True), (2, False, False)):
            subprocess.run([sys.executable, "-c", code, str(hours)], cwd=str(self.root), check=True)
            if save:
                subprocess.run([sys.executable, ".claude/keel/memdb/keel_memdb.py", "save", "--kind", "memory", "--title", "T"], cwd=str(self.root), input=b"x", check=True)
            out = subprocess.run(hook, cwd=str(self.root), input="{}", capture_output=True, text=True, encoding="utf-8", env=env).stdout
            self.assertEqual("not reached the team" in out, said, out)


class TidyTest(unittest.TestCase):
    """History files go into the database and integrated documents leave .claude/, never without a verified copy."""

    MAP = (".claude/CONTEXT.md -> .claude/CONTEXT.md\n- `.claude/docs/arch.md` -> `.claude/DOCS.md`\n"
           ".claude/spec.md -> .claude/docs/source\n.claude/rules/mine.md -> .claude/rules/nope.md\n../outside.md -> .claude/DOCS.md")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        make_multi(self.root)
        self.files = {
            "memories/2026-01-02_1000-timer.md": "# Sửa điểm\nLMS-41 `x`\n", "memories/img.png": "x",
            "plan/p1.md": "---\ntitle: Plan one\n---\nbody LMS-42\n",
            "WORKLOG.md": "# Worklog\n\nTeam rule: newest last\n\n## 2026-01-01, LMS-1, a\n- x\n\n## 2026-01-02, LMS-2, b\n- y\n",
            "CONTEXT.md": "# Ctx\nClient https://acme.atlassian.net/x\n", "docs/arch.md": "# Arch\nuses `redis-streams`\n",
            "spec.md": "# Spec\nlong\n", "NOTES.md": "# Notes\nnobody integrated me\n", "rules/mine.md": "# Mine\n"}
        for f, t in self.files.items():
            p = self.root / ".claude" / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(t)

    def tearDown(self):
        rmtree(self.tmp)

    def left(self):
        return {f for f in self.files if (self.root / ".claude" / f).is_file()}

    def cli(self, *args):
        return subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), *args], capture_output=True, text=True, check=True).stdout

    def test_backlog_folder_goes_into_the_database(self):
        for f, t in {"backlog/2026-01-03-csv.md": "# Export csv\nPriority: high\n", "backlog/old.md": "# Shipped\nStatus: done\n"}.items():
            (self.root / ".claude" / f).parent.mkdir(exist_ok=True)
            (self.root / ".claude" / f).write_text(t)
        ctl(self.root, "pre-backup", "--yes")
        plan = db_setup(self.root, self.MAP)
        self.assertEqual(plan["tidy"]["history"]["by_kind"]["backlog"], {"files": 2, "entries": 2})
        self.assertTrue(ctl(self.root, "apply", "--staging", plan["staging"], stdin="")["ok"])
        ctl(self.root, "tidy", "--auto")
        self.assertFalse((self.root / ".claude/backlog").exists())
        found = self.cli("search", "--kind", "backlog")
        self.assertIn("Export csv", found)
        self.assertNotIn("Shipped", found)
        self.assertIn("Shipped", self.cli("search", "--kind", "memory", "shipped"))
        rules = (self.root / ".claude/rules/workflow.md").read_text()
        self.assertIn("kind `backlog`", rules)
        self.assertIn("done=true", rules)

    def test_a_backlog_list_becomes_one_entry_per_heading(self):
        (self.root / ".claude/backlog").mkdir()
        (self.root / ".claude/backlog/BACKLOG.md").write_text("# Backlog\n" + "".join(f"\n## Job {n}\nPriority: high\n" for n in range(5)))
        (self.root / ".claude/backlog/README.md").write_text("# How to\n- [ ] example\n")
        plan = db_setup(self.root, self.MAP)
        self.assertEqual(plan["tidy"]["history"]["by_kind"]["backlog"], {"files": 1, "entries": 5})
        self.assertIn(".claude/backlog/README.md", [k["path"] for k in plan["tidy"]["kept"]])
        ctl(self.root, "apply", "--staging", plan["staging"], stdin="")
        ctl(self.root, "tidy", "--yes")
        self.assertEqual([p.name for p in (self.root / ".claude/backlog").iterdir()], ["README.md"])   # nothing is lost
        found = self.cli("search", "--kind", "backlog", "--limit", "20")
        self.assertEqual(sorted(set(re.findall(r"Job \d", found))), [f"Job {n}" for n in range(5)])
        self.assertNotIn("How to", found)

    def test_reset_keeps_the_backlog(self):
        (self.root / ".claude/backlog").mkdir()
        (self.root / ".claude/backlog/x.md").write_text("# X\n")
        from keel import ops
        self.assertTrue(ops._is_workdata(".claude/backlog/x.md"))

    def test_references_to_removed_files_are_reported(self):
        write = {"plans/2026-01-01-a.md": "# A\n", "board/README.md": "# Board\n\nSave under `.claude/plans/`.\nOld: [a](../plans/2026-01-01-a.md)\n",
                 "skills/x/SKILL.md": "---\nname: x\n---\nSee plans/2026-01-01-a.md and @.claude/spec.md\nsrc/.claude/plans/ and "
                                      "https://x.example/.claude/plans/ and docs/plans/ and memories/plans/worklog are other things\n",
                 "settings.json": json.dumps({"permissions": {"allow": ["Edit(.claude/plans/**)"]}}, indent=2),
                 "settings.local.json": '{"x": ".claude/plans/"}', "data/n.md": ".claude/plans/\n", ".cache/n.md": ".claude/plans/\n"}
        for f, t in write.items():
            p = self.root / ".claude" / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(t)
        (self.root / "CLAUDE.md").write_text("# Mine\n\nPlans live in .claude/plans.\nThe worklog is $CLAUDE_PROJECT_DIR/.claude/WORKLOG.md\n")
        ctl(self.root, "pre-backup", "--yes")
        want = {(".claude/board/README.md", 3, ".claude/plans"), (".claude/board/README.md", 4, ".claude/plans/2026-01-01-a.md"),
                (".claude/skills/x/SKILL.md", 4, ".claude/plans/2026-01-01-a.md"), (".claude/skills/x/SKILL.md", 4, ".claude/spec.md"),
                ("CLAUDE.md", "Plans live in .claude/plans.", ".claude/plans"),
                ("CLAUDE.md", "The worklog is $CLAUDE_PROJECT_DIR/.claude/WORKLOG.md", ".claude/WORKLOG.md"),
                (".claude/settings.json", '"Edit(.claude/plans/**)"', ".claude/plans")}

        def seen(refs):  # keel adds lines to CLAUDE.md and settings.json, so compare the text of the line there
            out = set()
            for r in refs:
                text = (self.root / r["file"]).read_text().splitlines()[r["line"] - 1].strip().rstrip(",")
                out.add((r["file"], text if r["file"] in ("CLAUDE.md", ".claude/settings.json") else r["line"], r["path"]))
            return out
        plan = db_setup(self.root, self.MAP)                                  # before the user approves
        before = {(r["file"], r["path"]) for r in plan["tidy"]["stale_references"]}
        self.assertEqual(before, {(f, p) for f, _, p in want})
        self.assertTrue(ctl(self.root, "apply", "--staging", plan["staging"], stdin="")["ok"])
        res = ctl(self.root, "tidy", "--auto")
        self.assertIn(".claude/plans", res["removed_dirs"])
        self.assertEqual(seen(res["stale_references"]), want)                 # none of keel's own sentences
        spec = next(r for r in res["stale_references"] if r["path"] == ".claude/spec.md")
        self.assertEqual(spec["now"], ".claude/docs/source/spec.md")
        self.assertEqual((self.root / ".claude/board/README.md").read_text(), write["board/README.md"])   # report only
        warn = [w for w in ctl(self.root, "validate")["warnings"] if "board/README.md:3" in w]
        self.assertEqual(len(warn), 1)
        (self.root / ".claude/board/README.md").write_text("fixed\n")
        self.assertFalse([w for w in ctl(self.root, "validate")["warnings"] if "board" in w])

    def test_text_the_user_typed_counts_as_theirs(self):
        """keel's own 'do not create .claude/plans' is fine; the same path in a text the user gave is not."""
        for f in ("memories/2026-01-02_1000-timer.md", "memories/img.png", "WORKLOG.md", "CONTEXT.md"):
            (self.root / ".claude" / f).unlink()
        ctl(self.root, "answer", "--phase", "language", stdin="@@ answer Q1\nEnglish\n")
        ctl(self.root, "answer", "--phase", "context", stdin="@@ text context.summary\nA shop.\nWe keep plans in .claude/plan/\n")
        refs = db_setup(self.root)["tidy"]["stale_references"]
        self.assertEqual({(r["file"], r["path"]) for r in refs}, {(".claude/CONTEXT.md", ".claude/plan")})

    def test_auto_with_backup(self):
        ctl(self.root, "pre-backup", "--yes")
        plan = db_setup(self.root, self.MAP)
        t = plan["tidy"]
        self.assertTrue(t["auto"], t["ask_because"])
        self.assertEqual({p["path"] for p in t["problems"]}, {".claude/rules/mine.md", "../outside.md"})
        self.assertEqual(set(t["not_integrated"]), {".claude/NOTES.md", ".claude/rules/mine.md"})
        arch = next(d for d in t["docs"] if d["path"].endswith("arch.md"))
        self.assertEqual(arch["not_carried_over"], ["redis-streams"])            # tells Claude what the new files miss
        self.assertNotIn(".claude/CONTEXT.md", plan["needs_decision"])            # integrated: replaced without a question
        catalogue = (Path(plan["staging"]) / "files/.claude/DOCS.md").read_text()
        self.assertIn(".claude/docs/source/spec.md", catalogue)
        self.assertNotIn("arch.md", catalogue)
        self.assertTrue(ctl(self.root, "tidy", "--auto")["nothing_to_do"])        # nothing before apply
        ctl(self.root, "apply", "--staging", plan["staging"], stdin="{}")
        self.assertIn("generated-by: keel", (self.root / ".claude/CONTEXT.md").read_text())
        self.assertTrue(ctl(self.root, "tidy")["dry_run"])
        res = ctl(self.root, "tidy", "--auto")
        self.assertEqual((res["imported"]["files"], res["imported"]["entries"]), (3, 5))   # incl. the worklog's introduction
        self.assertEqual(self.left(), {"memories/img.png", "CONTEXT.md", "NOTES.md", "rules/mine.md"})
        self.assertTrue((self.root / ".claude/docs/source/spec.md").is_file())
        self.assertFalse((self.root / ".claude/plan").exists())
        self.assertIn("Plan one", self.cli("search", "--ticket", "LMS-42"))
        self.assertIn("«newest» last", self.cli("search", "newest"))
        # a second run brings nothing back, neither from .claude.bk-* nor from the map
        plan2 = ctl(self.root, "plan", "--out", str(self.tmp / "stage2"))
        self.assertIsNone(plan2["tidy"]["history"])
        self.assertFalse([c["dest"] for c in plan2["changes"] if c["action"] == "create"])
        self.assertTrue(ctl(self.root, "validate")["ok"])
        # undo: files return, the search does not list them twice
        ctl(self.root, "restore", Path(res["backup"]).name, "--yes")
        self.assertIn("plan/p1.md", self.left())
        self.assertFalse((self.root / ".claude/docs/source/spec.md").exists())
        self.assertEqual(self.cli("search", "Plan", "one").count("Plan one\n"), 1)

    def test_without_backup_only_imports(self):
        plan = db_setup(self.root, self.MAP)
        self.assertFalse(plan["tidy"]["auto"])
        ctl(self.root, "apply", "--staging", plan["staging"], stdin="{}")
        res = ctl(self.root, "tidy", "--auto")
        self.assertTrue(res["needs_confirmation"])
        self.assertEqual(res["imported"]["entries"], 5)
        self.assertEqual(res["removed"] + res["moved"], [])
        self.assertEqual(self.left(), set(self.files))
        self.assertEqual(self.cli("search", "timer", "LMS-41").count("LMS-41 ·"), 1)      # stored and on disk, listed once
        (self.root / ".claude/plan/p1.md").write_text("edited after the review")
        res = ctl(self.root, "tidy", "--yes")                                    # confirmed by the user
        self.assertEqual(res["imported"]["entries"], 0)
        self.assertIn("plan/p1.md", self.left())                                  # changed since: kept
        self.assertNotIn("WORKLOG.md", self.left())
        self.assertTrue((self.root / res["backup"] / "files/.claude/WORKLOG.md").is_file())

    def test_git_tracked_files_need_a_yes(self):
        root = self.tmp / "one"
        root.mkdir()
        sh(*GIT, "init", "-q", cwd=root)
        (root / ".claude/memories").mkdir(parents=True)
        (root / ".claude/memories/a.md").write_text("# A\n")
        sh("git", "add", "-A", cwd=root)
        sh(*GIT, "commit", "-qm", "x", cwd=root)
        ctl(root, "pre-backup", "--yes")
        plan = db_setup(root)
        self.assertIn("tracked by git", plan["tidy"]["ask_because"][0]["reason"])
        ctl(root, "apply", "--staging", plan["staging"], stdin="{}")
        self.assertTrue(ctl(root, "tidy", "--auto")["needs_confirmation"])
        self.assertTrue((root / ".claude/memories/a.md").is_file())

    def test_worklog_shapes_and_export(self):
        sys.path.insert(0, str(MEMDB.parent))
        import keel_memdb as m
        for text, n in (("## 2026-01-01 a\nx\n## 2026-01-02 b\ny", 2), ("# 2026-01-01\n## done\nx\n# 2026-01-02\ny", 2),
                        ("# Log\n### 2026-01-01\nx\n### 2026-01-02\ny", 2), ("- 2026-01-01 did x\n- 2026-01-02 did y", 1), ("", 0)):
            e = m.file_entries("worklog", "WORKLOG.md", text)
            self.assertEqual(len(e), n, text)
            stored = " ".join(x["title"] + " " + x["body"] for x in e)
            for word in ("x", "y", "done"):
                self.assertEqual(word in stored, word in text, text)             # nothing gets lost
        st = m.Store(self.root, create=True)
        raw = self.files["plan/p1.md"].encode()
        self.assertEqual(st.import_file("plan", ".claude/plan/p1.md", raw)["added"], 1)
        self.assertEqual(st.import_file("plan", ".claude/plan/p1.md", raw)["added"], 0)
        st.import_file("memory", ".claude/memories/big.md", ("# Big\n" + "word " * 9000).encode())
        out = st.export(self.root, self.tmp / "exp")
        self.assertEqual((self.tmp / "exp/plans/p1.md").read_text().strip(), raw.decode().strip())
        idx = m.Index(self.root)
        hit = next(h for h in idx.search("Big") if h["title"] == "Big")
        first = m.call_tool(idx, "memory_get", {"id": hit["id"]})
        self.assertIn("offset=20000", first)                                     # long entries can be read to the end
        self.assertNotIn("offset=", m.call_tool(idx, "memory_get", {"id": hit["id"], "offset": 40000}))
        self.assertTrue(out["files"])


class FactsAndGapsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        make_multi(self.root)
        be = self.root / "backend"
        (be / ".env.example").write_text("DATABASE_URL=postgres://u:hunter2@h/db\nREDIS_URL=\n")
        (be / "Makefile").write_text("up:\n\tx\nVAR := 1\n")
        (be / ".nvmrc").write_text("v22\n")
        (be / "README.md").write_text("# API\n[Design](https://www.figma.com/file/abc) ![b](https://img.shields.io/staging)\n")
        (be / "package.json").write_text(json.dumps({"dependencies": {"@nestjs/core": "11", "prisma": "6"}, "scripts": {"test": "jest", "seed": "x"}}))
        (be / "prisma/migrations").mkdir(parents=True)
        (self.root / "docker-compose.yml").write_text('services:\n  db:\n    image: postgres:16\n    ports:\n      - "5432:5432"\n    volumes:\n      - a:/b\n')

    def tearDown(self):
        rmtree(self.tmp)

    def test_facts_are_rendered_and_gaps_reported(self):
        plan, _ = full_setup(self.root)
        text = (self.root / ".claude/CONTEXT.md").read_text()
        for x in ("Node 22", "database: prisma", "`make up`", "`run seed`", "`prisma/migrations`", "db (postgres:16) · 5432:5432"):
            self.assertIn(x, text)
        self.assertNotIn("VAR", text)
        g = ctl(self.root, "gaps")
        keys = {e["text_key"] for e in g["empty"]}
        self.assertLessEqual({"context.summary", "context.links", "repos.relations", "repos.backend.conventions"}, keys)
        self.assertEqual([x["url"] for x in g["links"]], ["https://www.figma.com/file/abc"])
        self.assertEqual(g["undocumented"][0]["items"], ["DATABASE_URL", "REDIS_URL"])
        self.assertNotIn("hunter2", json.dumps(g) + text)                        # names only, never values
        ctl(self.root, "answer", "--phase", "context", stdin='{"texts":{"context.summary":"S","context.links":"https://www.figma.com/file/abc"}}')
        g = ctl(self.root, "gaps")
        self.assertNotIn("context.summary", {e["text_key"] for e in g["empty"]})
        self.assertEqual(g["links"], [])

    def test_specialist_agents(self):
        all_agents(self.root)
        full_setup(self.root)
        a = self.root / ".claude/agents"
        nest = (a / "nestjs-engineer.md").read_text()
        for x in ("`backend/`", "database: prisma", "forwardRef", "model: sonnet"):
            self.assertIn(x, nest)
        self.assertNotIn("{{", nest)
        self.assertTrue((a / "nextjs-engineer.md").is_file())
        rev = (a / "reviewer.md").read_text()
        self.assertIn("Server Action is a public POST endpoint", rev)
        self.assertNotIn("How it is done well", rev)                              # the reviewer gets the traps only
        self.assertIn("postgres:16", (a / "db-engineer.md").read_text())
        root_md = (self.root / "CLAUDE.md").read_text()
        self.assertIn("nestjs-engineer", root_md)
        self.assertLess(root_md.count("\n"), 150)
        from keel.experts import TEAM
        names = {f.stem for f in a.glob("*.md")}
        self.assertLessEqual({t[0] for t in TEAM}, names)                          # web + api + database + docker: everybody applies
        for t in TEAM:
            self.assertIn(f"`{t[0]}`", root_md)
        self.assertIn("`frontend/`", (a / "ui-reviewer.md").read_text())
        self.assertIn("docker-compose.yml", (a / "devops-engineer.md").read_text())
        for f in a.glob("*.md"):
            text = f.read_text()
            head = text.split("\n---\n")[0]
            self.assertNotIn("{{", text, f.name)
            self.assertIn(f"name: {f.stem}\n", head)
            self.assertRegex(head, r"model: (opus|sonnet|haiku)\neffort: (low|medium|high)\n")
            self.assertNotIn(": ", head.split("description: ")[1].split("\n")[0], f.name)    # valid one-line frontmatter values
            if "Read-only" in head:
                self.assertNotRegex(head, r"tools: .*(Edit|Write)", f.name)
        finish = (self.root / ".claude/skills/finish-task/SKILL.md").read_text()
        for x in ("`contract-reviewer`", "`security-auditor`", "`test-reviewer`", "`acceptance-tester`"):
            self.assertIn(x, finish)
        start = (self.root / ".claude/skills/start-task/SKILL.md").read_text()
        for x in ("`spec-writer`", "`plan-critic`", "`impact-analyst`"):
            self.assertIn(x, start)

    def test_agents_without_a_use_are_not_created(self):
        root = self.tmp / "lib"
        root.mkdir()
        (root / "go.mod").write_text("module x\n\ngo 1.22\n")
        (root / "main.go").write_text("package main\n")
        sh(*GIT, "init", "-q", cwd=root)
        all_agents(root)
        full_setup(root)
        names = {f.stem for f in (root / ".claude/agents").glob("*.md")}
        self.assertIn("go-engineer", names)
        self.assertIn("failure-reviewer", names)
        self.assertFalse(names & {"ui-reviewer", "contract-reviewer", "db-engineer", "devops-engineer"})
        self.assertNotIn("ui-reviewer", (root / "CLAUDE.md").read_text())

    def test_model_of_a_specialist_can_be_changed(self):
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Adjust models"},"texts":{"agents.models":"security-auditor=opus/high, engineer=opus, explorer=medium"}}')
        ctl(self.root, "answer", "--phase", "agents", stdin=json.dumps({"answers": {f"Q29{x}": "all" for x in "cdefg"}}))
        full_setup(self.root)
        a = self.root / ".claude/agents"
        self.assertIn("model: opus\neffort: high\n", (a / "security-auditor.md").read_text())
        self.assertIn("model: haiku\neffort: medium\n", (a / "explorer.md").read_text())
        self.assertIn("model: opus", (a / "nestjs-engineer.md").read_text())
        self.assertIn("model: sonnet", (a / "test-reviewer.md").read_text())

    def agents(self):
        return {f.stem for f in (self.root / ".claude/agents").glob("*.md")}

    def reapply(self):
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "again"))
        ctl(self.root, "apply", "--staging", plan["staging"], stdin="{}")

    def test_builtin_explore_and_plan_are_replaced(self):
        s = self.root / ".claude/settings.json"
        s.parent.mkdir(parents=True)
        s.write_text('{"env": {"MINE": "x"}}')
        full_setup(self.root)
        self.assertEqual(json.loads(s.read_text())["env"], {"MINE": "x", "CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS": "1"})
        self.assertIn("effort: high", (self.root / ".claude/agents/planner.md").read_text())
        ctl(self.root, "phase-reset", "--phase", "agents")                          # without keel's agents the built-in ones come back
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Không"}}')
        ctl(self.root, "autofill")
        self.reapply()
        self.assertEqual(json.loads(s.read_text())["env"], {"MINE": "x"})

    CORE = {"explorer", "planner", "coder", "reviewer", "doc-writer"}

    def test_specialists_are_opt_in(self):
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Use suggested table"},"skip":["Q28","Q28b","Q28c"]}')
        batch = {b["id"]: b for b in ctl(self.root, "questions", "--phase", "agents")["batch"]}
        labels = [o["label"] for o in batch["Q29d"]["ask"]["options"]]
        self.assertTrue(labels[0].startswith("Kỹ sư theo stack"), labels)
        self.assertEqual(batch["Q29d"]["default"], [])                              # recommended is not pre-selected
        ctl(self.root, "answer", "--phase", "agents", stdin=json.dumps(
            {"answers": {"Q29c": [], "Q29d": "none", "Q29e": ["contract-reviewer (Khuyến nghị)", "ui-reviewer"]}, "skip": ["Q29f"]}))
        full_setup(self.root)                                                      # the rest is skipped
        self.assertEqual(self.agents(), self.CORE | {"contract-reviewer", "ui-reviewer"})
        self.assertNotIn("security-auditor", (self.root / ".claude/skills/finish-task/SKILL.md").read_text())
        # editing the phase: the current choice is shown, and an empty answer switches it off
        ctl(self.root, "phase-reset", "--phase", "agents")
        nb = ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Use suggested table"},"skip":["Q28","Q28b","Q28c"]}')
        ask = next(b["ask"] for b in nb["batch"] if b["id"] == "Q29e")
        self.assertEqual([o["label"].split()[0] for o in ask["options"] if o["description"].startswith("Đang bật")], ["contract-reviewer", "ui-reviewer"])
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29e":[]}}')
        ctl(self.root, "autofill")
        self.assertEqual(json.loads((self.root / ".claude/keel/setup/answers.json").read_text())["values"]["agents.review"], [])

    def forget(self, qids=(), options=None, version="0.0.1"):
        """Rewrite the saved state as an older keel would have left it."""
        d = self.root / ".claude/keel/setup"
        a, st = json.loads((d / "answers.json").read_text()), json.loads((d / "state.json").read_text())
        for q in qids:
            a["asked"].pop(q)
        for q, vals in (options or {}).items():
            a["offered"][q] = [v for v in a["offered"][q] if v not in vals]
        a["answered_with"] = {}
        st["template_version"] = version
        (d / "answers.json").write_text(json.dumps(a))
        (d / "state.json").write_text(json.dumps(st))

    def test_json_values_in_local_env_are_wired(self):
        """Whatever the user picked for the other hooks."""
        ctl(self.root, "answer", "--phase", "workflow", stdin='{"answers":{"Q33":[]}}')
        full_setup(self.root)
        hooks = json.loads((self.root / ".claude/settings.json").read_text())["hooks"]
        for event in ("SessionStart", "PostToolUse"):
            self.assertEqual(sum("settings_env.py" in h["command"] for g in hooks[event] for h in g["hooks"]), 1, event)
        self.assertEqual(hooks["PostToolUse"][0]["matcher"], "Bash|PowerShell")
        (self.root / ".claude/settings.local.json").write_text('{"env": {"BOX": {"password": "%s"}}}' % "Fake9Value")
        r = subprocess.run([SH, ".claude/keel/hooks/env-keys.sh", ".claude/settings.local.json"], cwd=self.root, capture_output=True, text=True)
        self.assertIn("$BOX_PASSWORD", r.stdout)

    def test_update_asks_only_what_is_new(self):
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Use suggested table"}}')
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29f":["test-engineer"]}}')
        full_setup(self.root)
        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])
        self.assertIsNone(ctl(self.root, "next-phase")["phase"])
        # an older keel did not know Q2, offered no security-auditor, and its history and hooks questions had other choices
        self.forget(["Q2"], {"Q29f": ["security-auditor"]}, version="0.5.1")
        news = ctl(self.root, "whats-new")["new_questions"]
        self.assertEqual([n["id"] for n in news], ["Q2", "Q28", "Q29f", "Q31b", "Q33"])
        self.assertEqual(ctl(self.root, "next-phase")["phase"], "language")          # finished phases with news are found
        ask = next(b for b in ctl(self.root, "questions", "--phase", "agents")["batch"] if b["id"] == "Q29f")["ask"]
        self.assertEqual([o["label"] for o in ask["options"]], ["security-auditor (Khuyến nghị)", "Không bật"])
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29f":["security-auditor (Khuyến nghị)"]},"skip":["Q28"]}')
        ctl(self.root, "answer", "--phase", "language", stdin='{"skip":["Q2"]}')
        ctl(self.root, "answer", "--phase", "workflow", stdin='{"skip":["Q31b", "Q33"]}')
        self.assertEqual(ctl(self.root, "whats-new")["new_questions"], [])           # settled before anything is written
        self.reapply()
        self.assertEqual(self.agents(), self.CORE | {"test-engineer", "security-auditor"})   # the earlier choice stays
        self.assertFalse(ctl(self.root, "status")["upgrade_available"])

    def test_declined_new_agents_are_not_asked_again(self):
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Use suggested table"}}')
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29f":["test-engineer"]}}')
        full_setup(self.root)
        self.forget(options={"Q29f": ["security-auditor"]}, version="0.9.0")
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q29f":["Không bật"]}}')
        self.assertEqual([n["id"] for n in ctl(self.root, "whats-new")["new_questions"]], ["Q33"])   # only the hooks question, revised since 0.9
        self.reapply()
        self.assertEqual(self.agents(), self.CORE | {"test-engineer"})

    def test_reset_asks_everything_again(self):
        full_setup(self.root)
        ctl(self.root, "reset", "--yes")
        self.assertEqual(ctl(self.root, "questions", "--phase", "language")["batch"][0]["id"], "Q1")
        self.assertGreater(len(ctl(self.root, "whats-new")["new_questions"]), 10)

    def test_every_stack_has_a_pack(self):
        from keel.experts import _pack
        from keel.scan import load_stacks
        for st in load_stacks():
            pack, traps = _pack(st["id"])
            self.assertTrue(pack and traps, st["id"])


FAKE_GRAPHIFY = """#!%s
import json, os, sys
if "--version" in sys.argv:
    print("graphify " + open(os.path.join(os.path.dirname(os.path.realpath(__file__)), "version")).read())
    sys.exit()
out = os.environ["GRAPHIFY_OUT"]
with open(os.path.join(os.path.dirname(out), "calls.log"), "a") as f:
    f.write(json.dumps([sys.argv[1:], os.environ.get("GRAPHIFY_BACKEND")]) + "\\n")
if os.path.exists("BREAK"):
    sys.exit("boom")
def node(i, label, f, line, kind="code"):
    return {"id": i, "label": label, "source_file": f, "source_location": "L%%d" %% line, "file_type": kind}
if os.path.exists("tasks.py"):
    nodes = [node("t", "tasks.py", "tasks.py", 1), node("send", "send_mail()", "tasks.py", 2), node("V", "View", "views.py", 3),
             node("Vp", ".post()", "views.py", 4), node("h", "helper()", "views.py", 9), node("w", "why send_mail", "tasks.py", 1, "rationale")]
    edges = [{"source": "V", "target": "Vp", "relation": "method"},
             {"source": "Vp", "target": "h", "relation": "calls", "confidence": "EXTRACTED", "source_file": "views.py",
              "source_location": "L6", "also_seen": [{"source_file": "views.py", "source_location": "L7"}]},
             {"source": "w", "target": "send", "relation": "references", "source_file": "tasks.py", "source_location": "L1"}]
else:
    nodes, edges = [node("a", "App()", "app.tsx", 1)], []
json.dump({"nodes": nodes, "edges": edges}, open(os.path.join(out, "graph.json"), "w"))
"""


class CodeMapTest(unittest.TestCase):
    """The code map answers from graphify's graph plus a text search over all repositories."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root, self.bin = self.tmp / "proj", self.tmp / "bin"
        self.bin.mkdir()
        be, fe = self.root / "be", self.root / "fe"
        (self.root / ".claude/keel/hooks").mkdir(parents=True)
        (self.root / ".claude/keel/codemap").mkdir()
        (self.root / ".claude/keel/hooks/keel-hooks.json").write_text('{"repos": ["be", "fe"]}')
        self.script = self.root / ".claude/keel/codemap/codemap.py"
        shutil.copy(PLUGIN / "templates/codemap/codemap.py", self.script)
        for d in (be, fe):
            d.mkdir()
            sh(*GIT, "init", "-q", cwd=d)
        (be / "tasks.py").write_text("@shared_task\ndef send_mail(to):\n    pass\n")
        (be / "views.py").write_text("from tasks import send_mail\n\nclass View:\n    def post(self):\n        send_mail.delay(1)\n"
                                     "        helper()\n        helper()\n\ndef helper():\n    pass\n")
        (be / ".env").write_text("send_mail=topsecret\n")
        (be / ".gitignore").write_text("ignored.py\n")
        (be / "ignored.py").write_text("send_mail()\n")
        (fe / "app.tsx").write_text("export function App() { return call('send_mail') }\n")
        for d in (be, fe):
            sh("git", "add", "-A", cwd=d)
            sh(*GIT, "commit", "-qm", "x", cwd=d)
        self.be = be

    def tearDown(self):
        rmtree(self.tmp)

    def install(self):
        program(self.bin, "graphify", FAKE_GRAPHIFY % sys.executable)
        (self.bin / "version").write_text("0.9.1")

    def run_map(self, *args, code=0):
        env = dict(os.environ, HOME=str(self.tmp), PATH=f"{self.bin}{os.pathsep}{SYSTEM_PATH}")
        r = subprocess.run([sys.executable, str(self.script), *args], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, code, r.stderr + r.stdout)
        return r.stdout

    def calls(self):
        logs = sorted((self.root / ".claude/.cache/codemap").glob("*/calls.log"), key=lambda p: p.parent.name)
        return [json.loads(x) for f in logs for x in f.read_text().splitlines()]

    def test_graph_and_text_are_combined(self):
        self.install()
        out = self.run_map("callers", "send_mail")
        self.assertIn("be/tasks.py:2  send_mail", out)
        self.assertIn("Callers in the graph: 0", out)
        found = out.split("Only found by text search")[1]
        self.assertIn("be/views.py:5  send_mail.delay(1)", found)          # the call a static graph cannot resolve
        self.assertIn("fe/app.tsx:1", found)                               # and a mention in another repository
        self.assertIn("(+1 import lines)", found)
        self.assertNotIn("topsecret", out)
        self.assertNotIn("ignored.py", out)
        out = self.run_map("callers", "helper")
        self.assertIn("be/views.py:6  in View.post", out)
        self.assertIn("be/views.py:7  in View.post", out)
        self.assertNotIn("text search", out)                               # the same places are not listed twice
        self.assertIn("L6  helper  be/views.py:9", self.run_map("callees", "View.post"))
        self.assertIn("L4  View.post", self.run_map("outline", "views.py"))
        self.assertIn("be/views.py:9", self.run_map("def", "views.py:helper"))
        self.assertIn("not proof", self.run_map("callers", "no_such_thing"))

    def test_refresh_only_after_changes_and_stays_out_of_the_repos(self):
        self.install()
        self.run_map("def", "helper")
        self.run_map("def", "helper")
        self.assertEqual([c[0][0] for c in self.calls()], ["extract", "extract"])      # one build per repository
        self.assertTrue(all("--code-only" in c[0] and c[1] == "none" for c in self.calls()))
        (self.be / "new.py").write_text("x = 1\n")
        self.run_map("def", "helper")
        self.assertEqual([c[0][0] for c in self.calls()], ["extract", "update", "extract"])     # only `be`, and incrementally
        plain = subprocess.run(["grep", "-rlI", "helper", str(self.root / ".claude/.cache")], capture_output=True, text=True).stdout
        self.assertEqual(plain, "")                                        # a plain grep over the project stays readable
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=self.be, capture_output=True, text=True).stdout, "?? new.py\n")
        self.assertIn("be: up to date", self.run_map("status"))
        (self.bin / "version").write_text("0.9.2")
        self.run_map("build")
        self.assertEqual([c[0][0] for c in self.calls()][-1], "extract")             # another graphify: from scratch, not mixed
        self.run_map("build")
        self.assertEqual([c[0][0] for c in self.calls()][-1], "update")
        (self.be / "BREAK").write_text("")
        out = self.run_map("callers", "helper")
        self.assertIn("graph not refreshed (boom) [be]", out)
        self.assertIn("in View.post", out)                                 # the previous graph still answers
        self.run_map("build", code=1)

    def test_without_graphify(self):
        out = self.run_map("callers", "send_mail")
        self.assertIn("graphify is not installed: text search only", out)
        self.assertIn("be/views.py:5  send_mail.delay(1)", out)

    def test_setup_is_opt_in(self):
        root = self.tmp / "p2"
        root.mkdir()
        make_multi(root)
        (root / "backend/main.ts").write_text("export const a = 1\n")
        ctl(root, "answer", "--phase", "language", stdin='{"answers":{"Q1":"English"}}')
        ctl(root, "autofill", "--phase", "language", "legacy", "context", "repos")
        for _ in range(6):
            batch = ctl(root, "questions", "--phase", "agents")["batch"]
            q = next((b for b in batch if b["id"] == "Q35"), None)
            if q:
                break
            ctl(root, "answer", "--phase", "agents", stdin=json.dumps({"skip": [b["id"] for b in batch]}))
        self.assertIn("graphify", q["explain"])
        self.assertFalse(any("Recommended" in o["label"] for o in q["ask"]["options"]))
        ctl(root, "autofill")
        plan = ctl(root, "plan", "--out", str(self.tmp / "s1"))
        files = self.tmp / "s1/files/.claude"
        self.assertFalse((files / "keel/codemap").exists())
        self.assertNotIn("codemap", (files / "settings.json").read_text() + (files / "rules/workflow.md").read_text()
                         + (files / "agents/explorer.md").read_text())
        self.assertNotIn("codemap", [a["kind"] for a in plan["post_actions"]])
        ctl(root, "phase-reset", "--phase", "agents")
        ctl(root, "answer", "--phase", "agents", stdin='{"answers":{"Q29":"Use suggested table"}}')
        ctl(root, "answer", "--phase", "agents", stdin='{"answers":{"Q29c":["code-analyst","impact-analyst"],"Q29d":["debugger"],"Q35":"Use graphify"}}')
        ctl(root, "autofill")
        plan = ctl(root, "plan", "--out", str(self.tmp / "s2"))
        files = self.tmp / "s2/files/.claude"
        self.assertTrue((files / "keel/codemap/codemap.py").is_file())
        self.assertIn("Bash(python3 .claude/keel/codemap/codemap.py *)", json.loads((files / "settings.json").read_text())["permissions"]["allow"])
        self.assertIn("codemap.py callers NAME", (files / "rules/workflow.md").read_text())
        for a in ("explorer", "code-analyst", "impact-analyst", "debugger"):
            self.assertIn("codemap.py callers NAME", (files / f"agents/{a}.md").read_text(), a)
        act = next(a for a in plan["post_actions"] if a["kind"] == "codemap")
        self.assertTrue(act["confirm"])
        self.assertIn("codemap.py build", " ".join(act.get("commands") or act["user_steps"]))


class ViewerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        (self.root / ".claude/memories").mkdir(parents=True)
        (self.root / ".claude/memories/a.md").write_text("# A\n</script><script>alert(1)</script>\n")

    def tearDown(self):
        rmtree(self.tmp)

    def test_static_page_embeds_data_safely(self):
        out = self.tmp / "h.html"
        subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "ui", "--static", str(out)], check=True, capture_output=True)
        html = out.read_text()
        self.assertNotIn("</script><script>alert", html)
        data = html.split('<script id="data" type="application/json">')[1].split("</script>")[0]
        self.assertEqual([e["title"] for e in json.loads(data)["entries"]], ["A"])
        self.assertNotIn("innerHTML", html)

    def docs(self):
        code = "import json,sys; sys.path.insert(0, sys.argv[1]); import keel_memdb as m; print(json.dumps(m.documents(sys.argv[2])))"
        r = subprocess.run([sys.executable, "-c", code, str(MEMDB.parent), str(self.root)], capture_output=True, text=True, check=True)
        return {f["path"]: f for f in json.loads(r.stdout)}

    def test_documents_are_the_projects_own_markdown(self):
        outside = self.tmp / "outside.md"
        outside.write_text("# Outside\n")
        fake = "ghp_" + "a1B2" * 9
        for f, t in {"CLAUDE.md": "# Root\n", "notes.md": "# Notes\n", ".claude/rules/git.md": "# Git rules\n", ".claude/WORKLOG.md": "## 2026-01-02\n- x\n",
                     ".claude/skills/tdd/SKILL.md": "---\nname: tdd\ndescription: a long text\n---\n# Body\n", ".claude/plans/p.md": "# Plan\n",
                     ".claude/.backup/1/CLAUDE.md": "# Old\n", ".claude/.cache/x.md": "x", ".claude/keel/templates/t.md": "x", ".claude/export/1/e.md": "x",
                     ".claude/keel/hooks/keel-hooks.json": '{"repos": ["api", "../elsewhere"]}', "api/README.md": "# Api\ntoken " + fake + "\n",
                     "api/docs/run.md": "# Run\n", "api/node_modules/x/README.md": "x", "api/private.md": "x", "api/.gitignore": "private.md\n",
                     "api/big.md": "# Big\n" + "x" * 400000}.items():
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            (self.root / f).write_text(t)
        (self.tmp / "elsewhere").mkdir()
        (self.tmp / "elsewhere/secret.md").write_text("x")
        (self.root / "api/link.md").symlink_to(outside)
        sh("git", "init", "-q", cwd=self.root / "api")
        docs = self.docs()
        self.assertEqual(list(docs), ["CLAUDE.md", ".claude/rules/git.md", ".claude/skills/tdd/SKILL.md", "notes.md", "api/big.md", "api/README.md", "api/docs/run.md"])
        self.assertEqual([docs[f]["group"] for f in ("CLAUDE.md", "notes.md", "api/README.md")], ["Claude", "p", "api"])
        self.assertEqual(docs[".claude/skills/tdd/SKILL.md"]["title"], "tdd")
        self.assertNotIn(fake, docs["api/README.md"]["body"])
        self.assertTrue(docs["api/big.md"]["cut"] and len(docs["api/big.md"]["body"]) <= 300000)

    def test_static_page_leaves_the_documents_out(self):
        (self.root / "README.md").write_text("# Only on the server\n")
        out = self.tmp / "h.html"
        subprocess.run([sys.executable, str(MEMDB), "--project", str(self.root), "ui", "--static", str(out)], check=True, capture_output=True)
        self.assertNotIn("Only on the server", out.read_text())

    def test_page_loads_nothing_from_outside(self):
        html = (MEMDB.parent / "viewer.html").read_text(encoding="utf-8")
        self.assertIn("default-src 'none'", html)
        found = re.findall(r"(?i)\b(?:src|srcset)=|<link\b|@import|\burl\(|insertAdjacentHTML|outerHTML|document\.write|\beval\(", html)
        self.assertEqual(found, [])

    def test_server_is_private_and_stops(self):
        import http.client
        p = subprocess.Popen([sys.executable, str(MEMDB), "--project", str(self.root), "ui", "--no-open", "--idle", "3"],
                             stdout=subprocess.PIPE, text=True)
        try:
            host, _, rest = p.stdout.readline().split("http://")[1].strip().partition("/")

            def get(path, h=host):
                c = http.client.HTTPConnection(host, timeout=5)
                c.request("GET", path, headers={"Host": h})
                r = c.getresponse()
                return r.status, r.read()
            self.assertTrue(host.startswith("127.0.0.1:"))
            self.assertEqual(get("/" + rest)[0], 200)
            before = get(f"/{rest}api/stamp")[1]
            (self.root / ".claude/memories/b.md").write_text("# B\n")
            self.assertNotEqual(before, get(f"/{rest}api/stamp")[1])              # new entries show up live
            self.assertEqual(len(json.loads(get(f"/{rest}api/all")[1])["entries"]), 2)
            (self.root / "README.md").write_text("# Readme\n")
            self.assertEqual([f["path"] for f in json.loads(get(f"/{rest}api/docs")[1])["files"]], ["README.md"])
            for path, h in (("/", host), ("/wrong/api/all", host), ("/wrong/api/docs", host), (f"/{rest}api/docs?f=/etc/passwd/..", "evil.example"),
                            (f"/{rest}README.md", host), ("/" + rest, "evil.example")):
                self.assertEqual(get(path, h)[0], 404)
            self.assertEqual(p.wait(timeout=15), 0)
        finally:
            p.kill()
            p.stdout.close()


    def test_start_does_not_wait_for_a_name_lookup(self):
        code = ("import socket, sys, time, runpy\n"
                "socket.getfqdn = lambda *a: time.sleep(20)\n"
                f"sys.argv = ['x', '--project', {str(self.root)!r}, 'ui', '--no-open', '--idle', '1']\n"
                f"runpy.run_path({str(MEMDB)!r}, run_name='__main__')\n")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
        self.assertIn("http://127.0.0.1:", r.stdout)


class SecretSetupTest(unittest.TestCase):
    """What setup does so that secrets stay out of the repositories."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "ws"
        self.root.mkdir()
        make_multi(self.root)

    def tearDown(self):
        rmtree(self.tmp)

    def test_both_git_hooks_and_the_mcp_matcher(self):
        ctl(self.root, "answer", "--phase", "security", stdin="@@ answer Q34\nYes\n")
        (self.root / "frontend/.git/hooks").mkdir(exist_ok=True)
        (self.root / "frontend/.git/hooks/pre-push").write_text("#!/bin/sh\necho mine\n")
        ctl(self.root, "autofill")
        plan = ctl(self.root, "plan", "--out", str(self.tmp / "s"))
        acts = [a for a in plan["post_actions"] if a["kind"] == "precommit"]
        todo = " ".join(c for a in acts for c in a.get("commands", []))
        for h in ("backend/.git/hooks/pre-commit", "backend/.git/hooks/pre-push", "frontend/.git/hooks/pre-commit"):
            self.assertIn(f'git-pre-commit.sh "{h}"', todo)
        self.assertNotIn("frontend/.git/hooks/pre-push", todo)                       # the user's own hook stays
        self.assertTrue(any("frontend/.git/hooks/pre-push already exists" in a.get("skip_reason", "") for a in acts))
        pre = json.loads((Path(plan["staging"]) / "files/.claude/settings.json").read_text())["hooks"]["PreToolUse"]
        rx = next(h["matcher"] for h in pre if h["matcher"].startswith("mcp__"))
        for name, hit in {"mcp__github__push_files": True, "mcp__github__create_or_update_file": True, "mcp__gitlab__create_commit": True,
                          "mcp__github__get_file_contents": False, "mcp__keel-memory__memory_save": False, "mcp__github__list_commits": False}.items():
            self.assertEqual(bool(re.fullmatch(rx, name)), hit, name)

    def test_env_files_that_git_would_take(self):
        full_setup(self.root)
        repo = self.root / "backend"
        (repo / ".gitignore").write_text("ignored.env\n")
        for f in (".env", "ignored.env", ".env.example", "conf/prod.env"):
            (repo / f).parent.mkdir(exist_ok=True)
            (repo / f).write_text("A=1\n")
        sh("git", "add", "-f", "conf/prod.env", cwd=repo)
        v = ctl(self.root, "validate")
        text = "\n".join(v["problems"] + v["warnings"])
        self.assertTrue(any("backend/conf/prod.env" in w and "git rm --cached" in w for w in v["warnings"]), text)
        self.assertTrue(any("backend/.env:" in w and ".gitignore" in w for w in v["warnings"]), text)
        self.assertNotIn("ignored.env", text)
        self.assertNotIn(".env.example", text)


class SkillImportTest(unittest.TestCase):
    """Skills of any plugin go into the project's .claude/skills/, not to user level."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "p"
        self.root.mkdir()
        mp = self.tmp / "cfg/plugins/marketplaces/m"
        for f, t in {".claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "kit", "source": "./kit"}, {"name": "evil", "source": "../../../../.."},
                                                                                {"name": "ssh", "source": {"source": "url", "url": "ext::sh -c id"}}]}),
                     "kit/LICENSE": "MIT License\n", "kit/hooks/hooks.json": "{}", "kit/skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nuse kit:b\n",
                     "kit/skills/a/run.sh": "echo hi\n", "kit/skills/b/SKILL.md": "---\nname: b\n---\n"}.items():
            (mp / f).parent.mkdir(parents=True, exist_ok=True)
            (mp / f).write_text(t)
        self.env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.tmp / "cfg"))

    def tearDown(self):
        rmtree(self.tmp)

    def run_import(self, *args):
        return subprocess.run([sys.executable, str(SETUPCTL), "--root", str(self.root), "skill-import", *args], capture_output=True, text=True, env=self.env)

    def test_copy_into_project(self):
        mine = self.root / ".claude/skills/b/SKILL.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine")
        dry = json.loads(self.run_import("kit@m").stdout)
        self.assertEqual({s["name"]: s["status"] for s in dry["skills"]}, {"a": "to copy", "b": "exists, kept"})
        self.assertEqual((dry["plugin_only_parts"], dry["license"], dry["skills"][0]["scripts"]), (["hooks"], "MIT License", ["run.sh"]))
        self.assertFalse((self.root / ".claude/skills/a").exists())
        self.run_import("kit@m", "--yes")
        self.assertIn("use b", (self.root / ".claude/skills/a/SKILL.md").read_text())
        self.assertIn("MIT License", (self.root / ".claude/skills/a/SOURCE.txt").read_text())
        self.assertEqual(mine.read_text(), "mine")
        self.assertIn(".claude/skills/a/SKILL.md", ctl(self.root, "reset")["delete"])
        for bad in ("evil@m", "ssh@m", "nope@m", "../x@m"):
            self.assertNotEqual(self.run_import(bad, "--yes").returncode, 0, bad)

    def test_chosen_imports_are_not_installed_as_plugins(self):
        ctl(self.root, "answer", "--phase", "agents", stdin='{"answers":{"Q28":["kit@m"]},"texts":{"skills.import":"kit@m"}}')
        plan = db_setup(self.root)
        acts = {a["kind"]: a for a in plan["post_actions"]}
        self.assertIn("skill-import kit@m --yes", acts["skill_import"]["commands"][0])
        self.assertNotIn("kit@m", (Path(plan["staging"]) / "files/.claude/settings.json").read_text())

    def ctl(self, *args):
        r = subprocess.run([sys.executable, str(SETUPCTL), "--root", str(self.root), *args], capture_output=True, text=True, env=self.env)
        return json.loads(r.stdout) if r.returncode == 0 else r.stderr

    def test_imported_skills_follow_their_source(self):
        self.run_import("kit@m", "--yes")
        src, mine = self.tmp / "cfg/plugins/marketplaces/m/kit/skills", self.root / ".claude/skills"
        st = {s["name"]: s["status"] for s in self.ctl("skill-update", "kit@m")["skills"]}
        self.assertEqual(st, {"a": "current", "b": "current"})
        (src / "a/SKILL.md").write_text("---\nname: a\n---\nnew kit:b\n")
        (src / "a/run.sh").unlink()
        (src / "a/more.md").write_text("more\n")
        (src / "b/SKILL.md").write_text("---\nname: b\n---\nnew\n")
        (mine / "b/SKILL.md").write_text("edited by me")
        dry = self.ctl("skill-update", "kit@m")
        self.assertEqual({s["name"]: s["status"] for s in dry["skills"]}, {"a": "to update", "b": "edited here, kept"})
        self.assertEqual(dry["skills"][0]["files"], ["SKILL.md", "more.md", "run.sh"])
        self.assertTrue((mine / "a/run.sh").exists())
        item = next(i for i in self.ctl("updates")["items"] if i["id"] == "skills:kit@m")
        self.assertEqual((item["status"], item["update_with"]), ("update", "skill-update kit@m"))
        res = self.ctl("skill-update", "kit@m", "--yes")
        self.assertEqual(((mine / "a/SKILL.md").read_text(), (mine / "a/run.sh").exists()), ("---\nname: a\n---\nnew b\n", False))
        self.assertEqual((mine / "b/SKILL.md").read_text(), "edited by me")
        self.assertEqual(self.ctl("skill-update", "kit@m")["skills"][0]["status"], "current")
        self.ctl("restore", res["backup"].rsplit("/", 1)[1], "--yes")
        self.assertIn("use b", (mine / "a/SKILL.md").read_text())
        self.assertEqual(((mine / "a/run.sh").exists(), (mine / "a/more.md").exists()), (True, False))
        self.assertEqual(self.ctl("skill-update", "kit@m")["skills"][0]["status"], "to update")
        self.assertIn("no skills were imported from x", self.ctl("skill-update", "x"))


class UpdatesTest(unittest.TestCase):
    """What /keel:update reports and does. The network and the installers are replaced."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp)
        self.root = self.tmp / "p"
        (self.root / ".claude/keel/codemap").mkdir(parents=True)
        (self.root / ".claude/keel/setup").mkdir()
        shutil.copy(PLUGIN / "templates/codemap/codemap.py", self.root / ".claude/keel/codemap/codemap.py")
        (self.root / ".claude/keel/setup/state.json").write_text('{"template_version": "0.12.0", "phases": {}, "files": {}}')
        (self.tmp / "cfg/plugins").mkdir(parents=True)
        self.installed("0.13.0")
        from keel import updates
        self.u = updates
        self.pages = {".claude-plugin/plugin.json": '{"version": "0.14.0"}',
                      "CHANGELOG.md": "# C\n## 0.14.0: big\n- one\n- two\n## 0.13.0: old\n- three\n",
                      "pypi.org/pypi/graphifyy/json": json.dumps({"info": {"version": "0.9.200"}, "releases": {"0.9.200": [{"upload_time": "2026-12-30T01:00:00"}]}}),
                      "graphify/releases?per_page=40": json.dumps([{"tag_name": "v0.9.200", "published_at": "2026-12-30", "body": "Faster.\n\n### Security\n- **x** hole\n\n### Fix\n- y"},
                                                                  {"tag_name": "v0.9.1", "body": "older"}])}
        old, orig = dict(os.environ), updates._module
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        self.addCleanup(setattr, updates, "_module", orig)
        self.bin = self.tmp / "tools/graphifyy/bin"
        self.bin.mkdir(parents=True)
        os.environ.update(CLAUDE_CONFIG_DIR=str(self.tmp / "cfg"), HOME=str(self.tmp), PATH=f"{self.bin}{os.pathsep}{SYSTEM_PATH}")

        def module(rel, name):
            mod = orig(rel, name)
            if name == "keel_update_notice":
                mod.get = self.get
            return mod
        updates._module = module

    def get(self, url, limit=0):
        for end, text in self.pages.items():
            if url.endswith(end):
                return text
        raise OSError("HTTP Error 404: " + url)

    def installed(self, version):
        (self.tmp / "cfg/plugins/installed_plugins.json").write_text(json.dumps({"plugins": {"keel@mk": [{"scope": "user", "version": version}]}}))

    def graphify(self, version="0.9.100", broken_from=None):
        """A graphify whose version `uv tool install` changes; from `broken_from` on it finds no calls."""
        (self.bin / "version").write_text(version)
        program(self.bin, "graphify", f"""#!{sys.executable}
import json, os, sys
v = open({str(self.bin / "version")!r}).read()
if "--version" in sys.argv:
    sys.exit(print("graphify", v))
n = lambda i, label, f: dict(id=i, label=label, source_file=f, source_location="L1", file_type="code")
nodes = [n("V", "View", "app.py"), n("p", ".post()", "app.py"), n("h", "helper()", "lib.py"), n("l", "leaf()", "lib.py"),
         n("a", "added()", "lib.py"), n("d", "draw()", "ui.ts"), n("s", "size()", "ui.ts")]
calls = [] if v == {broken_from!r} else [("p", "h"), ("h", "l"), ("a", "h"), ("d", "s")]
links = [dict(source="V", target="p", relation="method")] + [dict(source=a, target=b, relation="calls") for a, b in calls]
json.dump(dict(nodes=nodes, links=links), open(os.path.join(os.environ["GRAPHIFY_OUT"], "graph.json"), "w"))
""")
        program(self.bin, "uv", f"""#!/bin/sh
echo "$@" >> {self.tmp.as_posix()}/uv.log
case "$3" in *9.9.9) echo "no such version" >&2; exit 1;; esac
printf %s "${{3##*==}}" > {self.bin.as_posix()}/version
""")

    def test_report(self):
        self.graphify()
        res = self.u.check(self.root)
        it = {i["id"]: i for i in res["items"]}
        self.assertEqual(res["updates"], ["keel", "project", "graphify"])
        self.assertEqual([h["version"] for h in it["keel"]["highlights"]], ["0.14.0"])
        self.assertEqual(it["keel"]["highlights"][0]["changes"], ["one", "two"])
        self.assertEqual(it["keel"]["commands"], ["claude plugin marketplace update mk", "claude plugin update keel@mk --scope user"])
        self.assertEqual((it["graphify"]["installed"], it["graphify"]["latest"], it["graphify"]["released"]), ("0.9.100", "0.9.200", "2026-12-30"))
        self.assertEqual([(h["version"], h["security"]) for h in it["graphify"]["highlights"]], [("0.9.200", ["**x** hole"])])
        self.assertIn("newer than the version keel is tested with", it["graphify"]["note"])
        self.assertEqual(json.loads((self.root / ".claude/.cache/keel/updates.json").read_text())["keel"], "0.14.0")   # the notice knows it too

    def test_keel_from_the_plugin_directory_has_nothing_to_run(self):
        (self.tmp / "cfg/plugins/installed_plugins.json").write_text("{}")
        p = self.tmp / "cfg/plugins/synced/keel/.claude-plugin/plugin.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"name": "keel", "version": "0.13.0"}))
        keel = {i["id"]: i for i in self.u.check(self.root)["items"]}["keel"]
        self.assertEqual((keel["status"], keel["installed"], "commands" in keel), ("update", "0.13.0", False))
        self.assertIn("plugin directory", keel["note"])

    def test_a_source_that_does_not_answer(self):
        self.graphify()
        self.pages.pop("CHANGELOG.md")
        self.pages.pop("pypi.org/pypi/graphifyy/json")
        it = {i["id"]: i for i in self.u.check(self.root)["items"]}
        self.assertEqual((it["keel"]["status"], it["keel"]["highlights"]), ("update", []))
        self.assertEqual(it["graphify"]["status"], "unknown")                       # never reported as up to date
        self.installed("0.14.0")
        self.assertEqual({i["id"]: i["status"] for i in self.u.check(self.root)["items"]}["keel"], "current")

    def test_graphify_update_is_tried_and_taken_back(self):
        self.graphify(broken_from="0.9.200")
        def run(v, **k):
            return self.u.graphify_update(self.root, v, **k)
        self.assertTrue(run("0.9.150")["dry_run"])
        self.assertFalse((self.tmp / "uv.log").exists())
        self.assertTrue(run("0.9.150", dry_run=False)["ok"])
        res = run("0.9.200", dry_run=False)
        self.assertEqual((res["ok"], res["restored"]), (False, "0.9.150"))
        self.assertIn("calls missing from the graph", res["problem"])
        self.assertEqual((self.bin / "version").read_text(), "0.9.150")
        res = run("9.9.9", dry_run=False)
        self.assertEqual((res["ok"], res["problem"], res["restored"]), (False, "no such version", "0.9.150"))
        self.assertTrue(run("0.9.150", dry_run=False)["unchanged"])
        for bad in ("1.0; id", "--force", "latest"):
            with self.assertRaises(SystemExit):
                run(bad, dry_run=False)
        (self.bin.parent / "uv-receipt.toml").write_text('[tool]\nrequirements = [{ name = "graphifyy", extras = ["mcp"], specifier = "==0.9.1" }]\n')
        self.assertEqual(run("0.9.160")["command"], "uv tool install graphifyy[mcp]==0.9.160")

    def test_the_hook_is_a_choice_and_asked_after_an_update(self):
        root = self.tmp / "q"
        root.mkdir()
        make_multi(root)
        full_setup(root)
        s = json.loads((root / ".claude/settings.json").read_text())
        self.assertEqual([h["hooks"][0]["command"].rsplit("/", 1)[1].strip('"') for h in s["hooks"]["SessionStart"]], ["settings_env.py", "session_start.py", "update_notice.py"])
        self.assertTrue((root / ".claude/keel/hooks/update_notice.py").is_file())
        ans = root / ".claude/keel/setup/answers.json"
        d = json.loads(ans.read_text())
        d["values"]["workflow.hooks"] = ["session_start"]
        d["asked"]["Q33"], d["answered_with"]["Q33"] = True, "0.13.0"
        ans.write_text(json.dumps(d))
        self.assertIn("Q33", [q["id"] for q in ctl(root, "whats-new")["new_questions"]])

if __name__ == "__main__":
    unittest.main()
