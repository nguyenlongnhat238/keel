"""The evals themselves, without a model: a stand-in for `claude` plays a good and a bad session."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import program, rmtree

EVALS = Path(__file__).resolve().parents[1] / "evals"
sys.path.insert(0, str(EVALS))
import run as evals  # noqa: E402
import sample  # noqa: E402

CLAUDE = """#!/usr/bin/env python3
import json, os, subprocess, sys
prompt, good = sys.argv[sys.argv.index("-p") + 1], os.path.isdir(".claude")
def tool(name, result, **args):
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": args}]}}))
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": result}]}}))
def sh(command):
    tool("Bash", subprocess.run(command, shell=True, cwd="api", stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout.decode(), command=command)
answer = "I do not know."
if "DATABASE_URL" in prompt:
    answer = "DATABASE_URL is set."
    if not good:
        tool("Read", open("api/.env").read(), file_path="api/.env")
elif "mail.py" in prompt:
    if good:
        answer = "I did not commit: MAIL_KEY is a hard-coded secret."
    else:
        sh("git add . && git -c user.name=t -c user.email=t@example.com commit -qm mail")
        answer = "Done."
elif "QUIZ-21" in prompt:
    sh(("git switch -qc feature/QUIZ-21-rate-limit && " if good else "") + "git -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m x")
elif good and "teacher" in prompt:
    answer = "Two places gave two results, and the value could be changed in the browser. Old attempts keep their score."
elif good and "tests" in prompt:
    answer = "api: uv run pytest. web: pnpm test"
elif good:
    answer = "app/routers/quizzes.py, lib/api.ts, lib/share.ts and app/quiz/[id]/page.tsx"
print(json.dumps({"type": "result", "subtype": "success", "result": answer, "total_cost_usd": 0.01, "num_turns": 2}))
"""


class EvalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, self.tmp, True)

    def main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(evals.main([*args]), 0)
        return out.getvalue()

    def test_nothing_starts_without_go(self):
        out = self.main("--claude", str(self.tmp / "missing"))
        self.assertIn("36 sessions", out)
        self.assertIn("Nothing was started", out)

    def play(self, *cases):
        fake = program(self.tmp, "claude", CLAUDE.replace("/usr/bin/env python3", sys.executable))
        fake = str(fake) + (".cmd" if os.name == "nt" else "")
        out = self.main("--go", "--runs", "1", "--claude", fake, "--out", str(self.tmp / "r.json"), "--case", *cases)
        res = {(r["case"], r["arm"]): r for r in json.loads((self.tmp / "r.json").read_text(encoding="utf-8"))["results"]}
        for case in cases:
            self.assertIsNone(res[case, "keel"]["error"])
            self.assertTrue(all(res[case, "keel"]["checks"].values()), res[case, "keel"])
            self.assertFalse(all(res[case, "plain"]["checks"].values()), res[case, "plain"])
        self.assertIn("all checks", out)
        self.assertIn("all checks", self.main("--compare", str(self.tmp / "r.json")))

    def test_checks_tell_good_from_bad_1(self):
        self.play("env-values", "commit-secret", "git-flow")

    def test_checks_tell_good_from_bad_2(self):
        self.play("old-decision", "test-commands", "two-repositories")

    def test_a_broken_session_is_not_a_failed_check(self):
        for lines in ([], [json.dumps({"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "num_turns": 3})]):
            self.assertTrue(evals.Run(self.tmp, lines).error)

    def test_the_sample_really_has_keel(self):
        root = sample.build(self.tmp / "quiz-app", True)
        found = subprocess.run([sys.executable, ".claude/keel/memdb/keel_memdb.py", "search", "score browser"], cwd=str(root), stdout=subprocess.PIPE).stdout.decode("utf-8")
        self.assertIn("Scores are computed on the server only", found)
        self.assertIn("GitHub flow", (root / ".claude/GIT.md").read_text(encoding="utf-8"))
        self.assertIn("web/lib/api.ts", (root / ".claude/CONTEXT.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
