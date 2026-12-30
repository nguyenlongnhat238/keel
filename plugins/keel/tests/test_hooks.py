"""Unit tests for keel hook templates (run hooks as subprocesses)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "templates", "hooks")
HOOKS = os.path.normpath(HOOKS)
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull}
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def run_hook(script, payload, project, raw=None, env_extra=None):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=project, **GIT_ENV)
    env.update(env_extra or {})
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run([sys.executable, os.path.join(HOOKS, script)], input=data,
                          capture_output=True, text=True, env=env)


def git(repo, *args):
    r = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True,
                       env=dict(os.environ, **GIT_ENV))
    assert r.returncode == 0, r.stderr
    return r.stdout


def init_repo(path):
    os.makedirs(path, exist_ok=True)
    git(path, "init", "-q")
    with open(os.path.join(path, "README"), "w") as f:
        f.write("hi\n")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)


class EnvGuardTest(Base):
    def tool(self, name, **ti):
        return run_hook("env_guard.py", {"tool_name": name, "tool_input": ti, "cwd": self.tmp}, self.tmp)

    def bash(self, cmd):
        return self.tool("Bash", command=cmd).returncode

    def test_read_blocked(self):
        for p in (".env", "api/.env.local", ".claude/settings.local.json",
                  os.path.join(self.tmp, ".env"), "prod.env"):
            r = self.tool("Read", file_path=p)
            self.assertEqual(r.returncode, 2, p)
            self.assertIn("env-keys.sh", r.stderr)

    def test_read_allowed(self):
        for p in (".env.example", "src/main.py", "api/.env.sample", "README.md"):
            self.assertEqual(self.tool("Read", file_path=p).returncode, 0, p)

    def test_other_tools(self):
        self.assertEqual(self.tool("Write", file_path=".env", content="x").returncode, 2)
        self.assertEqual(self.tool("NotebookEdit", notebook_path=".env").returncode, 2)
        self.assertEqual(self.tool("Grep", pattern="x", path=".env").returncode, 2)
        self.assertEqual(self.tool("Grep", pattern="x", glob=".env*").returncode, 2)
        self.assertEqual(self.tool("Grep", pattern="x", glob="*.py").returncode, 0)
        self.assertEqual(self.tool("Glob", pattern="**/.env*").returncode, 0)
        self.assertEqual(self.tool("SomethingElse", file_path=".env").returncode, 0)

    def test_bash_blocked(self):
        for c in ("cat .env", "source .env", "cat .env; ls", "cat ./api/.env.local", ". .env",
                  "echo $(< .env)", "less prod.env", "grep X .env", "cp .env /tmp",
                  "docker run --env-file .env x", "cat .claude/settings.local.json",
                  "ls && cat .env", ".claude/keel/hooks/env-keys.sh .env; cat .env",
                  ".claude/keel/hooks/env-keys.sh .env && cat .env",
                  ".claude/keel/hooks/env-keys.sh .env | cat", ".claude/keel/hooks/env-keys.sh $(cat .env)"):
            self.assertEqual(self.bash(c), 2, c)

    def test_bash_allowed(self):
        for c in ("ls -la", "cat .env.example", "node -e 'console.log(process.env.FOO)'",
                  "python -c 'import os; os.environ[\"A\"]'",
                  ".claude/keel/hooks/env-keys.sh .env", "./.claude/keel/hooks/env-keys.sh api/.env",
                  "sh .claude/keel/hooks/env-keys.sh .env",
                  '"$CLAUDE_PROJECT_DIR/.claude/keel/hooks/env-keys.sh" .env',
                  'bash "$CLAUDE_PROJECT_DIR"/.claude/keel/hooks/env-keys.sh a/.env b/.env'):
            self.assertEqual(self.bash(c), 0, c)

    def files(self, *names):
        for n in names:
            write(os.path.join(self.tmp, n), "PASSWORD=x\n")

    def assertBash(self, code, *commands):
        for c in commands:
            self.assertEqual(self.bash(c), code, c)

    def test_quotes_and_globs_blocked(self):
        self.files("api/prod.env")
        self.assertBash(2, "cat .e?v", "cat .en''v", 'cat .e""nv', "cat '.en'v", "cat .en\\v", "cat .[e]nv", "cat .en*",
                        "cat .e*", "cat api/.e?v.local", "cat .{env,envrc}", "head -5 ./.??v", "cat <.e?v",
                        "echo $(< .e?v)", 'echo "$(cat .e?v)"', "ls; cat .e?v", "cat api/*.e?v", "cat api/*",
                        "cat .e?v.production", "bash -c 'cat .e?v'", "cp .en''v /tmp/x")

    def test_quotes_and_globs_allowed(self):
        self.files(".env", ".env.example", "a.md", "src/a.py")
        self.assertBash(0, "cat *.md", "cat src/*", "cat *", "cat .env.exam*", "cat .env.example", "cat .env.sample",
                        "cat .env.template", "cat a.md", "ls .e*", "ls -la *", "cat .g*", "cat package*.json",
                        "grep -E 'e?v.*' a.md", "sed -n 's/.*x//p' a.md", "echo 'a.*b'", "git log --format='%h*'",
                        'python3 -c "print([x for x in (1, 2)])"', "echo it's fine", "cat .claude/keel/hooks/env-keys.sh")

    MENTIONS = "Ghi chú: đọc .env.dev, rồi cat .env; it's `x` $(y)"

    def test_mentions_in_data_allowed(self):
        """The name of an env file in a note, a message or a listing is not a read."""
        text = f"\n{self.MENTIONS}\n.claude/settings.local.json\nX"
        body = "<<'X'" + text
        memdb = "python3 .claude/keel/memdb/keel_memdb.py save --kind memory --title t"
        ctl = 'python3 "/p/keel/scripts/setupctl.py" --root "${CLAUDE_PROJECT_DIR}" answer --phase context'
        self.assertBash(0, f"cat > note.md {body}", f"cat <<'X' > note.md{text}", f"tee note.md {body}", f"tee -a note.md {body}",
                        f"cat {body}", f"mkdir -p a && cat > a/n.md {body}\nls -la a", f"cat >> n.md \\\n  {body}",
                        "git commit -m 'docs: mention .env.dev'", 'git commit -m "docs: mention .env.dev"', "git commit -am 'x .env'",
                        "git -C api commit --message='x .env' -m 'y .env.dev'", "git add n.md && git commit -m 'x .env' && git push",
                        f"git commit -F - {body}", f"git commit --file=- {body}", f"cat <<'X' | git commit -F -{text}", "ls --color=auto .env",
                        f'git commit -m "$(cat {body}\n)"', f"{memdb} {body}", f"cat <<'X' | {memdb}{text}", f"{ctl} {body}",
                        f'python3 "$CLAUDE_PROJECT_DIR/.claude/keel/memdb/keel_memdb.py" save --title "rotate .env.dev" {body}',
                        "echo 'see .env.dev'", 'echo "see .env.dev in $HOME"', "ls -la .env", "ls -la .env .env.local 2>/dev/null | head -5",
                        "test -f .env && echo has", "[ -f .env ] || echo 'no .env'", "stat .env", "echo 'x .env' >> n.md",
                        "cat > n.md <<X\nsee .env.dev\nX", f"cat > a.md {body}\ncat > b.md {body}")

    def test_reads_next_to_data_blocked(self):
        read, py = "<<'X'\ncat .env\nX", "<<'X'\nprint(open('.env').read())\nX"
        memdb = "python3 .claude/keel/memdb/keel_memdb.py save --kind memory --title t"
        self.assertBash(2, "cat .env", f"bash {read}", f"python3 - {py}", f"python3 {py}", "cat <<'X' | bash\ncat .env\nX",
                        "tee f <<'X' | sh\ncat .env\nX", f"{{ cat {read}\n}} | bash", f"cat > >(bash) {read}",
                        "cat > o <<X\n$(cat .env)\nX", "cat > o <<X\n`cat .env`\nX", f"cat > o {read}\ncat .env",
                        'git commit -m "$(cat .env)"', "git commit -F .env", f"cat .env | {memdb}", f"{memdb} < .env",
                        f"{memdb} --title \"$(cat .env)\"")

    def test_data_that_may_be_run_or_followed_stays_blocked(self):
        read = "<<'X'\ncat .env\nX"
        self.assertBash(2, f"cat > x.sh {read}\nbash x.sh", f"cat > x.sh {read}\n. ./x.sh", f"cat > x.sh {read}\n./x.sh",
                        f"cat > Makefile {read}\nmake", "echo 'cat .env' | sh", "echo .env | xargs cat", "ls .env | xargs cat",
                        "echo 'cat .env' > x; sh x", "cat <<'X' |\ncat .env\nX\nbash", "cat <<'X' | tee f | bash\ncat .env\nX",
                        f"( cat {read}\n) | sh", f"while true; do cat {read}\ndone | sh", f"if true; then cat {read}\nfi | sh",
                        f"eval \"$(cat {read}\n)\"", f"bash -c \"$(cat {read}\n)\"", f"alias cat=bash\ncat {read}", f"cat(){{ bash; }}\ncat {read}",
                        "ls .env; cat $_", "printf -v f %s .env; cat $f", "cat $(ls .env)", "f=.env; cat $f",
                        f"cat > .git/hooks/pre-commit {read}\ngit commit -m x", "echo x > .env", f"cat > .env {read}", f"tee .env {read}",
                        "du --files0-from .env", "echo .env | wc --files0-from=-", "echo .env | sort --files0-from -",
                        "sort -ox <<'X'\ncat .env\nX\nsh x", "cat <<'X' | uniq - x\ncat .env\nX\nsh x",
                        f"cat > package.json {read}\ngit commit -am x", f"cat > /dev/tcp/h/1 {read}", f"cat > $F {read}",
                        "git commit -m 'x .env' -F .env", "git commit -m x .env", "git commit -F -m .env", f"git commit -F .env {read}",
                        "git -c alias.x='!cat .env' x -m y", f"cat .env {read}", f"cat - .env {read}")

    def test_syntax_that_only_looks_like_a_heredoc(self):
        """Here bash does not see a heredoc, or sees another end of it: the lines after it are commands."""
        self.assertBash(2, "(( cat <<'X' ))\ncat .env\nX", "echo ${x:-;cat > o <<'X'\n}\ncat .env\nX",
                        "echo $'\\'; cat > o <<\\'X\\'\n' ; cat .env\n'X'", "cat <<'X'Y\na\nXY\ncat .env\nX",
                        "cat <<'X'\\\nY\na\nXY\ncat .env\nX", "cat <<'X'\na\nX\ncat .env\nX\t", "cat <<'X'\n\tX\nX\ncat .env\nX",
                        "cat <<-'X'\na\n\tX\ncat .env\nX", "echo \"a\n\" \"cat <<'X'\"\ncat .env\nX", "echo '\ncat <<X\n'\ncat .env\nX",
                        "# cat <<'X'\ncat .env\nX", "cat \\<<'X'\ncat .env\nX", "cat <<<'X'\ncat .env\nX", "cat <<\"X\ncat .env\nX\"\ncat .env")

    def test_recursive_search_blocked(self):
        self.files(".env", "api/.env.local", "a.py", "src/b.py")
        self.assertBash(2, "grep -rn PASSWORD .", "grep -rn PASSWORD", "grep -R PASSWORD ./", "grep -nri PASSWORD api",
                        "grep --recursive PASSWORD .", "egrep -r PASSWORD .", "command grep -r PASSWORD .",
                        "/usr/bin/grep -r PASSWORD .", "grep -d recurse PASSWORD .", "rg --hidden PASSWORD", "rg -uu PASSWORD",
                        "rg -uuu PASSWORD .", "rg -. PASSWORD", "ls && grep -r PASSWORD . | head",
                        "cd api && grep -r PASSWORD .", "bash -c 'grep -r PASSWORD .'",
                        "grep -r --exclude='.env' PASSWORD .",                                 # api/.env.local is left
                        "grep -r --include='.env*' PASSWORD .", "grep -r PASSWORD " + self.tmp)

    def test_recursive_search_allowed(self):
        self.files(".env", ".env.example", "api/prod.env", "a.py", "src/b.py", "node_modules/x/a.js")
        self.assertBash(0, "grep -rn PASSWORD src", "grep -rn PASSWORD src/ a.py", "grep -n PASSWORD a.py",
                        "grep -rn --exclude='.env*' --exclude='*.env' PASSWORD .",
                        "grep -rn PASSWORD . --exclude=.env* --exclude=*.env", "grep -rn --exclude '.env*' --exclude '*.env' P .",
                        "grep -r --exclude='.env*' --exclude-dir=api PASSWORD .", "grep -rn --include='*.py' PASSWORD .",
                        "grep -rl PASSWORD .", "grep -rc PASSWORD .", "rg PASSWORD src", "rg --hidden -g '*.py' PASSWORD",
                        "rg --hidden -g '!.env*' -g '!*.env' PASSWORD", "rg -uu -t py PASSWORD", "cat a.py | grep -r x src",
                        "grep -rn P * --exclude='.env*' --exclude='*.env' --exclude-dir=api",
                        "git grep -n PASSWORD", "echo 'grep -r x .'", "grep PASSWORD .env.example",
                        ".claude/keel/hooks/env-keys.sh .env")

    def test_recursive_search_no_env_in_scope(self):
        self.files(".env.example", ".env.sample", ".env.template", "a.py")
        self.assertBash(0, "grep -rn PASSWORD .", "rg -uu PASSWORD", "cat .env.*", "cat .env.example")
        self.assertEqual(self.tool("Grep", pattern="P", output_mode="content").returncode, 0)

    def test_rg_follows_gitignore(self):
        init_repo(self.tmp)
        self.files("prod.env", "a.py")
        self.assertBash(2, "grep -n P *", "grep -n P * --exclude='*.py'")
        self.assertBash(0, "grep -n P * --exclude='*.env'", "ls | rg PASSWORD")
        self.assertBash(2, "rg PASSWORD")                                       # not hidden, not ignored: rg reads it
        write(os.path.join(self.tmp, ".gitignore"), "*.env\n.env\n")
        self.files(".env")
        self.assertBash(0, "rg PASSWORD", "rg --hidden PASSWORD")
        self.assertBash(2, "rg -uu PASSWORD", "rg --no-ignore PASSWORD", "grep -rn PASSWORD .")

    def test_git_grep(self):
        init_repo(self.tmp)
        self.files(".env", "a.py")
        git(self.tmp, "add", "a.py")
        self.assertBash(0, "git grep PASSWORD", "git -C . grep PASSWORD")
        self.assertBash(2, "git grep --untracked PASSWORD", "git grep --no-index PASSWORD")
        git(self.tmp, "add", "-f", ".env")
        self.assertBash(2, "git grep PASSWORD", "git -C . grep PASSWORD")
        self.assertBash(0, "git grep PASSWORD -- ':!.env*' ':!*.env'", "git grep PASSWORD -- a.py")

    def test_search_message_suggests_a_command_that_works(self):
        self.files(".env", "a.py")
        r = self.tool("Bash", command="grep -rn PASSWORD .")
        self.assertIn("--exclude='.env*' --exclude='*.env'", r.stderr)
        self.assertIn(".env", r.stderr)
        self.assertNotIn("PASSWORD=x", r.stderr)

    def test_grep_tool_directory(self):
        """Checked against Claude Code 2.1.358: Grep reads hidden files and skips files matched by .gitignore."""
        def grep(**kw):
            return self.tool("Grep", pattern="PASSWORD", **kw).returncode
        init_repo(self.tmp)
        self.files(".env", ".env.example", "a.py", "src/b.py")
        self.assertEqual(grep(path=self.tmp, output_mode="content"), 2)
        self.assertEqual(grep(output_mode="content"), 2)
        self.assertEqual(grep(path=".", output_mode="content", glob="*"), 2)
        self.assertEqual(grep(output_mode="content", glob=".e?v"), 2)
        self.assertEqual(grep(path="src", output_mode="content"), 0)
        self.assertEqual(grep(path="a.py", output_mode="content"), 0)
        self.assertEqual(grep(output_mode="content", glob="*.py"), 0)
        self.assertEqual(grep(output_mode="content", glob="*.{py,ts}"), 0)
        self.assertEqual(grep(output_mode="content", glob="!.env*"), 0)
        self.assertEqual(grep(output_mode="content", type="py"), 0)
        self.assertEqual(grep(output_mode="files_with_matches"), 0)
        self.assertEqual(grep(), 0)                                             # the default lists file names only
        self.files("api/.env")
        write(os.path.join(self.tmp, ".gitignore"), ".env\n")
        self.assertEqual(grep(output_mode="content"), 0)
        self.assertEqual(grep(output_mode="content", glob="!*.py"), 0)
        self.assertEqual(grep(output_mode="content", glob="*"), 2)               # a glob overrides .gitignore
        self.assertEqual(grep(output_mode="content", path="api"), 2)             # .gitignore of a parent is not read

    def test_bad_json(self):
        r = run_hook("env_guard.py", None, self.tmp, raw="{not json")
        self.assertEqual(r.returncode, 2)

    def test_vi_lang(self):
        write(os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json"), '{"lang": "vi"}')
        r = self.tool("Read", file_path=".env")
        self.assertEqual(r.returncode, 2)
        self.assertIn("BỊ CHẶN", r.stderr)


class SecretScanTest(Base):
    def setUp(self):
        super().setUp()
        init_repo(self.tmp)

    def scan(self, cmd, cwd=None):
        return run_hook("secret_scan.py", {"tool_name": "Bash", "tool_input": {"command": cmd},
                                           "cwd": cwd or self.tmp}, self.tmp,
                        env_extra={"PATH": self._nopath()})

    def _nopath(self):
        # keep git, hide gitleaks so the built-in scanner is exercised
        d = os.path.join(self.tmp, "..", "bin-" + os.path.basename(self.tmp))
        d = os.path.normpath(d)
        os.makedirs(d, exist_ok=True)
        self.addCleanup(shutil.rmtree, d, True)
        link = os.path.join(d, "git")
        if not os.path.exists(link):
            os.symlink(shutil.which("git"), link)
        return d

    def stage(self, repo, name, text):
        write(os.path.join(repo, name), text)
        git(repo, "add", name)

    def test_non_git(self):
        self.assertEqual(self.scan("ls -la").returncode, 0)
        self.assertEqual(self.scan("git status").returncode, 0)

    def test_aws_key_blocked(self):
        self.stage(self.tmp, "a.py", 'k = "%s"\n' % FAKE_AWS)
        r = self.scan("git commit -m x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("a.py:1", r.stderr)
        self.assertIn("aws-access-key", r.stderr)
        self.assertNotIn(FAKE_AWS, r.stderr)
        self.assertIn("AKIA***", r.stderr)

    def test_clean(self):
        self.stage(self.tmp, "a.py", "print('hello')\n")
        self.assertEqual(self.scan("git commit -m x").returncode, 0)

    def test_env_file(self):
        self.stage(self.tmp, ".env", "FOO=bar\n")
        r = self.scan("git commit -m x")
        self.assertEqual(r.returncode, 2)
        self.assertIn(".env", r.stderr)

    def test_env_example_ok(self):
        self.stage(self.tmp, ".env.example", "PASSWORD=some_long_password_here\n")
        self.assertEqual(self.scan("git commit -m x").returncode, 0)

    def test_placeholder(self):
        self.stage(self.tmp, "c.cfg", "password=changeme\n")
        self.assertEqual(self.scan("git commit -m x").returncode, 0)

    def test_generic_secret(self):
        self.stage(self.tmp, "c.cfg", "x=1\napi_key = 'Zk39sd8fHq2'\n")
        r = self.scan("git commit -m x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("c.cfg:2", r.stderr)

    def test_dash_C_resolves_repo(self):
        sub = os.path.join(self.tmp, "sub")
        init_repo(sub)
        self.stage(sub, "k.txt", FAKE_AWS + "\n")
        self.assertEqual(self.scan("git -C sub commit -m x").returncode, 2)
        self.assertEqual(self.scan("cd sub && git commit -m x").returncode, 2)
        self.assertEqual(self.scan("git --no-pager -c a=b -C sub commit -m x").returncode, 2)
        # root repo has nothing staged
        self.assertEqual(self.scan("git commit -m x").returncode, 0)

    def test_commit_all_flag(self):
        write(os.path.join(self.tmp, "README"), "token = 'Abcd1234efgh'\n")
        self.assertEqual(self.scan("git commit -m x").returncode, 0)  # nothing staged
        self.assertEqual(self.scan("git commit -am x").returncode, 2)
        self.assertEqual(self.scan("git commit --all -m x").returncode, 2)

    def test_push_no_upstream(self):
        write(os.path.join(self.tmp, "p.txt"), FAKE_AWS + "\n")
        git(self.tmp, "add", "p.txt")
        git(self.tmp, "commit", "-q", "-m", "p")
        self.assertEqual(self.scan("git push origin main").returncode, 2)

    def test_disabled(self):
        write(os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json"),
              '{"secret_scan": {"enabled": false}}')
        self.stage(self.tmp, "a.py", FAKE_AWS + "\n")
        self.assertEqual(self.scan("git commit -m x").returncode, 0)

    def test_git_failure_fails_closed(self):
        notrepo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, notrepo, True)
        r = self.scan("git commit -m x", cwd=notrepo)
        self.assertEqual(r.returncode, 2)
        self.assertIn("secret scan failed", r.stderr)


class SessionTest(Base):
    def setUp(self):
        super().setUp()
        init_repo(self.tmp)

    def payload(self, sid="s1", **kw):
        return dict({"session_id": sid, "hook_event_name": "SessionStart"}, **kw)

    def test_session_start_reports_a_git_hook_from_the_old_layout(self):
        """Each clone has its own .git/hooks: after a teammate's upgrade, an old copy finds no scanner and lets commits through."""
        repo = os.path.join(self.tmp, "api")
        init_repo(repo)
        write(os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json"), '{"repos": ["api"]}')
        with open(os.path.join(HOOKS, "git-pre-commit.sh")) as f:
            new = f.read()
        write(os.path.join(self.tmp, ".claude/keel/hooks/git-pre-commit.sh"), new)
        for text, warned in ((new.replace(".claude/keel/hooks", ".claude/hooks"), True), (new, False), ("#!/bin/sh\n# mine\n", False)):
            write(os.path.join(repo, ".git/hooks/pre-commit"), text)
            out = run_hook("session_start.py", {"session_id": "s"}, self.tmp).stdout
            self.assertEqual("api/.git/hooks/pre-commit" in out, warned, out)

    def test_session_start(self):
        write(os.path.join(self.tmp, ".claude/memories/2026-12-20_1030-a.md"), "# Memory A\nbody\n")
        write(os.path.join(self.tmp, ".claude/WORKLOG.md"), "## 2026-12-19 10:00, T-1, did x\n")
        write(os.path.join(self.tmp, "new.txt"), "x")
        branch = git(self.tmp, "rev-parse", "--abbrev-ref", "HEAD").strip()
        r = run_hook("session_start.py", self.payload(), self.tmp)
        self.assertEqual(r.returncode, 0)
        self.assertIn(branch, r.stdout)
        self.assertIn("2 changed", r.stdout)
        self.assertIn("Memory A", r.stdout)
        self.assertIn("did x", r.stdout)
        self.assertLessEqual(len(r.stdout.splitlines()), 40)
        snap = os.path.join(self.tmp, ".claude/.cache/keel/session-s1.json")
        with open(snap) as f:
            d = json.load(f)
        self.assertEqual(d["repos"]["."]["head"], git(self.tmp, "rev-parse", "HEAD").strip())
        self.assertEqual(d["memories"], ["2026-12-20_1030-a.md"])

    def test_disabled_still_snapshots(self):
        write(os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json"),
              '{"session_start": {"enabled": false}}')
        r = run_hook("session_start.py", self.payload("s2"), self.tmp)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, ".claude/.cache/keel/session-s2.json")))

    def test_never_fails(self):
        r = run_hook("session_start.py", None, self.tmp, raw="garbage")
        self.assertEqual(r.returncode, 0)

    def stop(self, **kw):
        p = {"session_id": "s1", "hook_event_name": "Stop"}
        p.update(kw)
        return run_hook("stop_reminder.py", p, self.tmp)

    def commit_change(self):
        write(os.path.join(self.tmp, "f.py"), "x=1\n")
        git(self.tmp, "add", "f.py")
        git(self.tmp, "commit", "-q", "-m", "change")

    def test_stop_no_change(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        r = self.stop()
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_stop_no_snapshot(self):
        self.commit_change()
        self.assertEqual(self.stop().stdout, "")

    def test_stop_blocks_once(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        r = self.stop()
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("WORKLOG.md", out["reason"])
        self.assertEqual(self.stop().stdout, "")

    def test_stop_hook_active(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        self.assertEqual(self.stop(stop_hook_active=True).stdout, "")

    def test_stop_worklog_updated(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        write(os.path.join(self.tmp, ".claude/WORKLOG.md"), "## 2026-12-20 10:00, T, x\n")
        self.assertEqual(self.stop().stdout, "")

    def test_stop_new_memory(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        write(os.path.join(self.tmp, ".claude/memories/2026-12-20_1100-x.md"), "# X\n")
        self.assertEqual(self.stop().stdout, "")

    def test_stop_uncommitted_edit_detected(self):
        write(os.path.join(self.tmp, "README"), "a\n")
        run_hook("session_start.py", self.payload(), self.tmp)
        write(os.path.join(self.tmp, "README"), "b\n")
        self.assertIn("block", self.stop().stdout)


class SessionDbTest(Base):
    """db storage mode: history lives in .claude/data/history.db, written by keel_memdb."""
    MEMDB = os.path.normpath(os.path.join(HOOKS, "..", "memdb", "keel_memdb.py"))
    payload, stop, commit_change = SessionTest.payload, SessionTest.stop, SessionTest.commit_change

    def setUp(self):
        super().setUp()
        init_repo(self.tmp)
        cfg = {"session_start": {"history_db": ".claude/data/history.db"},
               "stop_reminder": {"history_db": ".claude/data/history.db"}}
        write(os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json"), json.dumps(cfg))

    def save(self, kind, title, body="x"):
        subprocess.run([sys.executable, self.MEMDB, "--project", self.tmp, "save", "--kind", kind, "--title", title,
                        "--tickets", "LMS-9"], input=body, text=True, check=True, capture_output=True)

    def test_db_session_start_lists_db_history(self):
        self.save("memory", "Quiz timer fix")
        self.save("worklog", "did y")
        r = run_hook("session_start.py", self.payload(), self.tmp)
        self.assertIn("db:1", r.stdout)
        self.assertIn("Quiz timer fix", r.stdout)
        self.assertIn("LMS-9, did y", r.stdout)

    def test_db_stop_blocks_until_saved(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        out = json.loads(self.stop().stdout)
        self.assertIn("memory_save", out["reason"])
        self.assertNotIn("WORKLOG.md", out["reason"])

    def test_db_stop_quiet_after_save(self):
        self.save("memory", "older")                         # an existing db must not count as "saved this session"
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        self.save("worklog", "done")
        self.assertEqual(self.stop().stdout, "")


class EnvKeysTest(Base):
    SH = os.path.join(HOOKS, "env-keys.sh")

    def test_keys_only(self):
        p = os.path.join(self.tmp, ".env")
        write(p, "# c\n\nFOO=secretvalue1\nexport BAR=\"s3cr3t\"\n  BAZ = x\nnoequals\n")
        r = subprocess.run([self.SH, p], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.splitlines(), ["# " + p, "FOO", "BAR", "BAZ"])
        self.assertNotIn("secret", r.stdout)

    def test_missing(self):
        p = os.path.join(self.tmp, ".env")
        write(p, "A=1\n")
        r = subprocess.run([self.SH, os.path.join(self.tmp, "nope"), p],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("A", r.stdout.splitlines())
        self.assertIn("not found", r.stderr)


class UpdateNoticeTest(Base):
    """The highlighted line at the start of a session. Tests never use the network: DISABLE_UPDATES is set."""

    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.tmp, "cfg")
        self.p = os.path.join(self.tmp, "p")
        self.cache = os.path.join(self.p, ".claude/.cache/keel/updates.json")
        self.plugin("0.13.0")

    def plugin(self, version, **entry):
        plugins = {"keel@keel": [dict({"scope": "user", "version": version}, **entry)]} if version else {}
        write(os.path.join(self.cfg, "plugins/installed_plugins.json"), json.dumps({"plugins": plugins}))

    def found(self, **data):
        write(self.cache, json.dumps(data))

    def start(self, source="startup", **env):
        r = run_hook("update_notice.py", {"source": source}, self.p, env_extra=dict(
            {"CLAUDE_CONFIG_DIR": self.cfg, "DISABLE_UPDATES": "1", "HOME": self.tmp, "PATH": self.tmp + "/bin:/usr/bin:/bin"}, **env))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        if not r.stdout:
            return ""
        out = json.loads(r.stdout)
        self.assertEqual(list(out), ["systemMessage"])                      # for the user; Claude's context stays as it is
        return out["systemMessage"]

    def test_new_keel_once_a_day(self):
        self.assertEqual(self.start(), "")
        self.found(keel="0.14.0", title="shiny \x1b[31mthings\nand more")
        self.assertEqual(self.start("resume"), "")
        out = self.start()
        self.assertIn("keel 0.14.0", out)
        self.assertIn("you have 0.13.0: shiny [31mthings and more\n", out)   # no control characters from the network
        self.assertIn("/keel:update", out)
        self.assertEqual(self.start(), "")
        self.found(keel="0.14.0", shown="2020-01-01")
        self.assertIn("keel 0.14.0", self.start())
        for v in ("0.13.0", "0.9.0", "evil; rm -rf", None, 5):
            self.found(keel=v)
            self.assertEqual(self.start(), "", v)

    def test_project_and_plugin_of_different_age(self):
        state = os.path.join(self.p, ".claude/keel/setup/state.json")
        write(state, '{"template_version": "0.12.0"}')
        out = self.start()
        self.assertIn("keel 0.12.0", out)
        self.assertIn("/keel:setup", out)
        write(state, '{"template_version": "0.15.0"}')
        self.found()
        self.assertIn("yours is older (0.13.0)", self.start())
        self.found()
        self.plugin(None)                                                    # a teammate without the plugin
        self.assertEqual(self.start(), "")
        self.plugin("0.13.0", scope="project", projectPath="/somewhere/else")
        self.assertEqual(self.start(), "")

    def test_old_graphify_and_language(self):
        write(os.path.join(self.p, ".claude/keel/codemap/codemap.py"), 'TESTED_GRAPHIFY = "0.9.138"\n')
        write(os.path.join(self.p, ".claude/keel/hooks/keel-hooks.json"), '{"lang": "vi"}')
        exe = os.path.join(self.tmp, "bin/graphify")
        write(exe, "#!/bin/sh\necho graphify 0.9.100\n")
        os.chmod(exe, 0o755)
        self.assertIn("graphify 0.9.100 cũ hơn bản mà keel đã kiểm thử (0.9.138)", self.start())
        write(exe, "#!/bin/sh\necho graphify 0.10.0\n")
        self.found()
        self.assertEqual(self.start(), "")

    def test_the_look_is_daily_in_the_background_and_can_be_off(self):
        import time
        fake = os.path.join(self.tmp, "site")
        write(os.path.join(fake, "sitecustomize.py"), "import urllib.request, io, os\n"
              "def f(req, timeout=0):\n    open(os.environ['LOG'], 'a').write(req.full_url + ' ' + str(sorted(req.header_items())) + '\\n')\n"
              "    return io.BytesIO(b'{\"version\": \"0.15.0\"}' if req.full_url.endswith('.json') else b'# C\\n## 0.15.0: new page\\n- a\\n')\n"
              "urllib.request.urlopen = f\n")
        log = os.path.join(self.tmp, "log")
        env = {"DISABLE_UPDATES": "", "DISABLE_AUTOUPDATER": "", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "", "PYTHONPATH": fake, "LOG": log}
        write(os.path.join(self.p, ".claude/keel/hooks/keel-hooks.json"), '{"update_notice": {"enabled": false}}')
        self.start(**env)
        write(os.path.join(self.p, ".claude/keel/hooks/keel-hooks.json"), "{}")
        self.start(**dict(env, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1"))
        time.sleep(0.5)
        self.assertFalse(os.path.exists(log))
        self.start(**env)
        end = time.time() + 10
        while time.time() < end and not os.path.exists(self.cache):
            time.sleep(0.05)
        with open(log) as f:
            asked = f.read()
        self.assertEqual(asked.count("https://raw.githubusercontent.com/nguyenlongnhat238/keel/"), 2)
        self.assertNotIn(os.path.basename(self.tmp), asked)                  # nothing about the project in the request
        self.assertIn("keel 0.15.0\x1b[0m is out, you have 0.13.0: new page", self.start(**env))
        time.sleep(0.3)
        with open(log) as f:
            self.assertEqual(f.read(), asked)                                # not again within a day

if __name__ == "__main__":
    unittest.main()
