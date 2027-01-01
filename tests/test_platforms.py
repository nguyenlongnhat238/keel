"""What differs between Linux, macOS and Windows: the PowerShell tool, the Python command, file names, encodings, line ends."""
import ast
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import SH, rmtree
from test_hooks import HOOKS, Base, git, init_repo, run_hook, write

PLUGIN = Path(HOOKS).parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))


class CaseInsensitiveNamesTest(Base):
    """macOS and Windows open .env for `.ENV` too."""

    def test_other_spelling_of_a_protected_name(self):
        write(os.path.join(self.tmp, ".env"), "A=1\n")
        for tool, given in (("Read", {"file_path": ".ENV"}), ("Read", {"file_path": ".Claude/Settings.Local.json"}), ("Bash", {"command": "cat .ENV"}),
                            ("Bash", {"command": "cat .Env.Local"}), ("Bash", {"command": "cat .claude/SETTINGS.local.json"}), ("Grep", {"pattern": "x", "path": ".ENV"})):
            self.assertEqual(run_hook("env_guard.py", {"tool_name": tool, "tool_input": given, "cwd": self.tmp}, self.tmp).returncode, 2, given)
        for given in ({"file_path": ".ENV.example"}, {"file_path": "ENV.md"}):
            self.assertEqual(run_hook("env_guard.py", {"tool_name": "Read", "tool_input": given, "cwd": self.tmp}, self.tmp).returncode, 0, given)


class PowerShellTest(Base):
    """On Windows, Claude Code offers a PowerShell tool next to Bash. A hook that matches only Bash never sees its commands."""

    def setUp(self):
        super().setUp()
        init_repo(os.path.join(self.tmp, "api"))
        write(os.path.join(self.tmp, "api", ".env"), "DB_PASSWORD=q7Kx" + "92mfPw3z\n")

    def ps(self, hook, command, where=""):
        return run_hook(hook, {"tool_name": "PowerShell", "tool_input": {"command": command}, "cwd": os.path.join(self.tmp, where)}, self.tmp)

    def test_reading_env_files_is_blocked(self):
        for c in ("Get-Content .env", "gc .\\.env", "Get-Content -Path api\\.env -Raw", "type api/.env", "cat 'api\\.env'", "Get-Content .e`nv",
                  '[IO.File]::ReadAllText(".env")', "Get-Content api\\.env*", "gc api\\.e*", "Select-String PASS api\\.env", "sls PASS api\\*",
                  "Get-ChildItem api -Recurse | Select-String PASS", "gci -r -Force | sls PASS", "dir api | % { Get-Content $_ }",
                  "ls api -Recurse -File | Get-Content", "findstr /s PASS *", "Copy-Item api\\.env out.txt", "Get-Content .claude\\settings.local.json",
                  "$p = '.env'; gc $p", "Test-Path .env; gc .env", "grep -r PASS ."):
            self.assertEqual(self.ps("env_guard.py", c).returncode, 2, c)

    def test_ordinary_commands_pass(self):
        for c in ("Get-ChildItem", "ls api", "Get-ChildItem -Recurse", "Test-Path api\\.env", "Get-Content api\\README", "npm test", "Get-Content .env.example",
                  "Get-ChildItem api -Recurse -Filter *.ts | Select-String foo", "gci -r -Include *.py,*.md | sls foo", "git status", "$env:PATH", "gci api\\.env*",
                  "sh .claude/keel/hooks/env-keys.sh api/.env", "Get-Process | Select-String node", "git log | Select-String fix",
                  "git -C api commit -m 'document .env handling'"):
            r = self.ps("env_guard.py", c)
            self.assertEqual(r.returncode, 0, c + "\n" + r.stderr)

    def test_secrets_are_kept_out_of_git(self):
        write(os.path.join(self.tmp, "api", "conf.ts"), "const p = 'q7Kx" + "92mfPw3z'\n")
        for c in ("git add .; git commit -m x", "git add conf.ts; if ($?) { git commit -m x }", "& git add conf.ts; & git commit -m x",
                  "cd ..\\api; git add .\\conf.ts && git commit -m x"):
            r = self.ps("secret_scan.py", c, "api")
            self.assertEqual(r.returncode, 2, c)
            self.assertIn("DB_PASSWORD", r.stderr)
        self.assertEqual(self.ps("secret_scan.py", "git add README; git commit -m x", "api").returncode, 0)


@unittest.skipUnless(SH, "needs sh (Git Bash on Windows)")
class LauncherTest(Base):
    """run.sh starts a hook with whatever Python this machine has."""

    def run_sh(self, path, *args, **env):
        return subprocess.run([SH, os.path.join(HOOKS, "run.sh"), *args], input=b"{}", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=dict({k: v for k, v in os.environ.items() if k != "OS"}, PATH=path, **env))

    def fake(self, name, text):
        p = os.path.join(self.tmp, "bin", name)
        write(p, "#!%s\n%s\n" % (SH, text))
        os.chmod(p, 0o755)
        return os.path.dirname(p)

    @unittest.skipIf(os.name == "nt", "fakes are shell scripts")
    def test_finds_a_python_that_runs(self):
        bin = self.fake("python", 'echo "python $*"')
        script = os.path.join(HOOKS, "env_guard.py")
        self.assertEqual(self.run_sh(bin, script, "a b").stdout.decode().strip(), "python %s a b" % script)
        self.fake("python3", 'echo "python3 $*"')
        self.assertEqual(self.run_sh(bin, script).stdout.decode().strip(), "python3 " + script)
        self.fake("python3", "exit 49")  # Windows: a link to the Microsoft Store
        self.assertEqual(self.run_sh(bin, script, OS="Windows_NT").stdout.decode().strip(), "python " + script)
        os.remove(os.path.join(bin, "python"))
        self.fake("py", 'echo "py $*"')
        self.assertEqual(self.run_sh(bin, script, OS="Windows_NT").stdout.decode().strip(), "py -3 " + script)

    @unittest.skipIf(os.name == "nt", "Windows finds python.exe in more places than PATH")
    def test_says_what_is_missing(self):
        r = self.run_sh(self.tmp, "x.py")
        self.assertEqual(r.returncode, 1)
        self.assertIn(b"Python 3.8", r.stderr)

    def test_passes_exit_code_and_input_on(self):
        r = subprocess.run([SH, os.path.join(HOOKS, "run.sh"), os.path.join(HOOKS, "env_guard.py")], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": ".env"}, "cwd": self.tmp}).encode(), env=dict(os.environ, CLAUDE_PROJECT_DIR=self.tmp))
        self.assertEqual(r.returncode, 2, r.stderr)


class GitBashTest(unittest.TestCase):
    def test_a_windows_project_without_git_bash_is_told(self):
        from unittest import mock
        from keel import health
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(rmtree, tmp, True)
        (tmp / ".claude").mkdir()
        (tmp / ".claude/settings.json").write_text('{"hooks": {"PreToolUse": []}}', encoding="utf-8")
        git = tmp / "Git/cmd/git.exe"
        git.parent.mkdir(parents=True)
        git.write_text("")
        scan = {"windows": True, "repos": []}
        with mock.patch.object(health.shutil, "which", lambda n: str(git)), mock.patch.dict(os.environ, {"CLAUDE_CODE_GIT_BASH_PATH": ""}):
            self.assertTrue([p for p in health.validate(tmp, scan)["problems"] if "Git for Windows" in p])
            self.assertFalse([p for p in health.validate(tmp, {"repos": []})["problems"] if "Git for Windows" in p])
            (tmp / "Git/bin").mkdir()
            (tmp / "Git/bin/bash.exe").write_text("")
            self.assertFalse([p for p in health.validate(tmp, scan)["problems"] if "Git for Windows" in p])


class PathTest(unittest.TestCase):
    def test_no_backslash_from_normpath(self):
        """os.path.normpath writes \\ on Windows; what goes into plans and messages uses util.norm_path."""
        found = [f"{p.name}:{n}" for p in (PLUGIN / "scripts").rglob("*.py") for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if "os.path.normpath" in line and "def norm_path" not in line and "as_posix" not in line]
        self.assertEqual(found, [])

    def test_line_ends_of_windows_change_no_hash(self):
        from keel.util import sha256_bytes
        self.assertEqual(sha256_bytes(b"a\r\nb\r\n"), sha256_bytes(b"a\nb\n"))
        self.assertNotEqual(sha256_bytes(b"\0a\r\n"), sha256_bytes(b"\0a\n"))     # a picture is not text


class EncodingTest(unittest.TestCase):
    """Windows reads and writes files and pipes in an old code page unless told otherwise."""

    FILES = [p for d in ("scripts", "templates") for p in sorted((PLUGIN / d).rglob("*.py")) if "vendor" not in p.parts]

    def test_every_text_file_names_its_encoding(self):
        bad = []
        for f in self.FILES:
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if not isinstance(n, ast.Call):
                    continue
                name = n.func.id if isinstance(n.func, ast.Name) else n.func.attr if isinstance(n.func, ast.Attribute) else ""
                kw = {k.arg: k.value for k in n.keywords}
                if name == "open" and isinstance(n.func, ast.Name):
                    mode = n.args[1] if len(n.args) > 1 else kw.get("mode")
                    wrong = "encoding" not in kw and "b" not in str(getattr(mode, "value", ""))
                elif name in ("read_text", "write_text") and isinstance(n.func, ast.Attribute):
                    wrong = "encoding" not in kw and len(n.args) < (1 if name == "read_text" else 2)
                elif name in ("run", "Popen", "check_output"):
                    wrong = ("text" in kw or "universal_newlines" in kw) and "encoding" not in kw
                else:
                    continue
                if wrong:
                    bad.append("%s:%d" % (f.relative_to(PLUGIN), n.lineno))
        self.assertEqual(bad, [])

    def test_input_and_output_do_not_depend_on_the_locale(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(rmtree, tmp, True)
        env = dict(os.environ, PYTHONIOENCODING="ascii", PYTHONUTF8="0", CLAUDE_PROJECT_DIR=tmp)
        r = subprocess.run([sys.executable, str(PLUGIN / "scripts/setupctl.py"), "--root", tmp, "answer", "--phase", "language"], env=env,
                           input="@@ answer Q1\nTiếng Việt\n".encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Ngôn ngữ", r.stdout.decode("utf-8"))
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "memory_save", "arguments": {"kind": "memory", "title": "Sửa lỗi", "body": "Đã sửa"}}}
        find = dict(call, id=2, params={"name": "memory_search", "arguments": {"query": "sửa"}})
        r = subprocess.run([sys.executable, str(PLUGIN / "templates/memdb/keel_memdb.py"), "--project", tmp, "serve", "--store", "db"], env=env,
                           input="".join(json.dumps(c, ensure_ascii=False) + "\n" for c in (call, find)).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn("Sửa lỗi", r.stdout.decode("utf-8"))
        write(os.path.join(tmp, ".claude/keel/hooks/keel-hooks.json"), '{"lang": "vi"}')
        r = subprocess.run([sys.executable, os.path.join(HOOKS, "env_guard.py")], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": "thư mục/.env"}, "cwd": tmp}, ensure_ascii=False).encode())
        self.assertEqual(r.returncode, 2)
        self.assertIn("thư mục/.env", r.stderr.decode("utf-8"))


class LineEndTest(Base):
    def test_a_windows_checkout_is_not_an_edit(self):
        """git turns line ends into CRLF on Windows; that must not look like a change by the user."""
        sys.path.insert(0, str(PLUGIN / "scripts"))
        from keel.util import sha256_file
        a, b, c = (Path(self.tmp) / n for n in "abc")
        a.write_bytes(b"x\ny\n")
        b.write_bytes(b"x\r\ny\r\n")
        c.write_bytes(b"\0x\r\ny\r\n")
        self.assertEqual(sha256_file(a), sha256_file(b))
        self.assertNotEqual(sha256_file(a), sha256_file(c))

    def test_scripts_are_checked_out_with_lf(self):
        root = PLUGIN.parents[1]
        self.assertEqual([p for p in root.glob("plugins/keel/templates/**/*.sh") if b"\r" in p.read_bytes()], [])
        self.assertIn("eol=lf", (root / ".gitattributes").read_text())


if __name__ == "__main__":
    unittest.main()
