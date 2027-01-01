"""Unit tests for keel hook templates (run hooks as subprocesses)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "keel", "templates", "hooks")
HOOKS = os.path.normpath(HOOKS)
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull,  # and not the ignore file of this machine (~/.config/git/ignore) either
           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.excludesFile", "GIT_CONFIG_VALUE_0": os.devnull}
def git_bash(name):
    """sh or bash. On Windows the ones that come with git: the first `bash` on PATH can be the start of WSL."""
    if os.name == "nt":
        top = os.path.dirname(os.path.dirname(shutil.which("git")))
        for d in (top, os.path.dirname(top)):
            if os.path.isfile(os.path.join(d, "bin", name + ".exe")):
                return os.path.join(d, "bin", name + ".exe")
    return shutil.which(name)


SH, BASH = git_bash("sh"), git_bash("bash")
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

    def test_taking_an_env_file_out_of_git(self):
        """The fix for a staged or tracked env file reads nothing."""
        for cmd in ("git rm --cached .env", "git rm -r --cached -- .env api/.env.local", "git reset -q .env", "git reset HEAD -- .env", "git restore --staged .env",
                    "git -C api rm --cached .env && git commit -m x", "git check-ignore -v .env", "git ls-files .env"):
            self.assertEqual(self.bash(cmd), 0, cmd)
        for cmd in ("git rm .env", "git rm -f .env", "git restore .env", "git restore --staged --worktree .env", "git restore -SW .env", "git reset -p .env", "git diff .env",
                    "git restore --staged -p .env", "git rm --cached .env; cat .env", "git show HEAD:.env", "git rm --cached x > .env", "git rm --cached $(cat .env)", "git ls-files .env | xargs cat", "cat $(git ls-files .env)", "cat `git ls-files .env`"):
            self.assertEqual(self.bash(cmd), 2, cmd)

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
                        "grep -r --include='.env*' PASSWORD .", "grep -r PASSWORD " + self.tmp.replace(os.sep, "/"))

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


class SecretBase(Base):
    def setUp(self):
        super().setUp()
        init_repo(self.tmp)

    def scan(self, cmd, cwd=None):
        return run_hook("secret_scan.py", {"tool_name": "Bash", "tool_input": {"command": cmd},
                                           "cwd": cwd or self.tmp}, self.tmp,
                        env_extra={"PATH": self._nopath()})

    def _nopath(self):
        # keep git, hide gitleaks so the built-in scanner is exercised
        if os.name == "nt":  # a link would not do there: git.exe finds its own files from where it is
            return os.path.dirname(shutil.which("git"))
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


class SecretScanTest(SecretBase):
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


RAND = "q7Rz" + "K2vX" + "9mTb" + "4LwN" + "8sYd"          # looks random, is no real key
FAKE_PASS, FAKE_URL_PASS = "Zebra" + "!77x", "P4ss" + "-w0rdX"


class SecretLeakTest(SecretBase):
    """Ways a secret or an env file used to get past the scan."""

    def blocked(self, cmd, *texts, cwd=None):
        r = self.scan(cmd, cwd)
        self.assertEqual(r.returncode, 2, f"{cmd!r} went through")
        self.assertNotIn("secret scan failed", r.stderr)
        for t in texts:
            self.assertIn(t, r.stderr)
        self.assertNotIn(RAND, r.stderr)
        return r

    def passes(self, cmd, cwd=None):
        r = self.scan(cmd, cwd)
        self.assertEqual(r.returncode, 0, f"{cmd!r}: {r.stderr}")

    def commit(self, name, text, repo=None, msg="c"):
        self.stage(repo or self.tmp, name, text)
        git(repo or self.tmp, "commit", "-q", "-m", msg)

    def remote(self, name="origin"):
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare, True)
        git(bare, "init", "-q", "--bare")
        git(self.tmp, "remote", "add", name, bare)
        git(self.tmp, "push", "-q", "-u", name, "HEAD")
        return bare

    # ---- what a commit takes in
    def test_add_and_commit_in_one_command(self):
        write(os.path.join(self.tmp, "a.py"), 'k = "%s"\n' % FAKE_AWS)
        write(os.path.join(self.tmp, "sub/b.txt"), "fine\n")
        before = git(self.tmp, "status", "--porcelain")
        for cmd in ("git add . && git commit -m x", "git add -A; git commit -m x", "git add a.py\ngit commit -m x", "git stage a.py && git commit -m x",
                    "(git add . && git commit -m x)", "bash -c 'git add . && git commit -m x'", "if true; then git add a.py; git commit -m x; fi",
                    "cd sub && git add .. && cd .. && git commit -m x", 'F=a.py; git add "$F" && git commit -m x', "git add $(ls) && git commit -m x",
                    "ls | xargs git add && git commit -m x", "eval 'git add . && git commit -m x'", "git add nope.txt a.py && git commit -m x"):
            self.blocked(cmd, "a.py:1")
        self.passes("git add sub && git commit -m x")
        self.assertEqual(git(self.tmp, "status", "--porcelain"), before)               # looking changes nothing
        self.assertEqual(git(self.tmp, "count-objects").split()[0], "3")

    def test_env_file_added_in_the_same_command(self):
        write(os.path.join(self.tmp, ".env"), "A=1\n")
        self.blocked("git add . && git commit -m x", ".env")
        self.blocked("git add -f .env && git commit -m x", ".env")
        self.blocked("echo A=1 > new/.env && git add new/.env && git commit -m x", "new/.env")   # does not exist yet
        write(os.path.join(self.tmp, ".gitignore"), ".env\n")
        self.passes("git add . && git commit -m x")
        git(self.tmp, "add", "-f", ".env")
        self.passes("git reset -q .env && git commit -m x")
        self.passes("git rm --cached .env && git add .gitignore && git commit -m x")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, ".env")))

    def test_paths_given_to_commit(self):
        self.commit("a.py", "x = 1\n")
        write(os.path.join(self.tmp, "a.py"), 'k = "%s"\n' % FAKE_AWS)
        self.blocked("git commit a.py -m x", "a.py:1")
        self.blocked("git commit -m x -- a.py", "a.py:1")
        self.passes("git commit -m a.py")
        self.blocked("git commit -vam x", "a.py:1")

    def test_first_commit_of_a_new_repository(self):
        d = os.path.join(tempfile.mkdtemp(), "new")
        self.addCleanup(shutil.rmtree, os.path.dirname(d), True)
        write(os.path.join(d, ".env"), "A=1\n")
        self.blocked("git init && git add . && git commit -m init", ".env", cwd=d)
        self.assertEqual(os.listdir(d), [".env"])
        write(os.path.join(d, ".gitignore"), ".env\n")
        self.passes("git init && git add . && git commit -m init", cwd=d)

    def test_message_and_heredoc(self):
        self.stage(self.tmp, "ok.txt", "fine\n")
        self.blocked('git commit -m "use %s"' % FAKE_AWS)
        self.blocked("git commit -F - <<'EOF'\nuse %s\nEOF" % FAKE_AWS)
        self.passes("git commit -m \"$(cat <<'EOF'\nfix: don't \"push\" README; it's fine\nEOF\n)\"")
        self.stage(self.tmp, "a.txt", FAKE_AWS + "\n")
        self.blocked("git commit -m \"$(cat <<'EOF'\nfix: don't \"push\" README; it's fine\nEOF\n)\"", "a.txt:1")

    def test_alias(self):
        git(self.tmp, "config", "alias.ci", "commit -v")
        git(self.tmp, "config", "alias.save", "!git add -A && git commit")
        self.stage(self.tmp, "a.txt", FAKE_AWS + "\n")
        self.blocked("git ci -m x", "a.txt:1")
        self.blocked("git save -m x", "a.txt:1")

    def test_diff_settings_do_not_hide_content(self):
        self.stage(self.tmp, "a.json", '{"k": "%s"}\n' % FAKE_AWS)
        write(os.path.join(self.tmp, ".gitattributes"), "*.json -diff\n*.txt diff=x\n")
        self.blocked("git commit -m x", "a.json:1")
        git(self.tmp, "config", "diff.external", "true")
        git(self.tmp, "config", "diff.x.textconv", "true")
        git(self.tmp, "config", "diff.noprefix", "true")
        self.blocked("git commit -m x", "a.json:1")
        git(self.tmp, "reset", "-q")
        self.stage(self.tmp, "ff.txt", "a\fb %s\n" % FAKE_AWS)                          # a form feed is not a new line
        self.blocked("git commit -m x", "ff.txt:1")

    def test_names(self):
        for n in ("thư mục/.env", 'a "b"/.env.local', "prod.env", ".env-prod", ".env_staging", "env.production", "server.p12", "release.jks", ".netrc",
                  "infra/terraform.tfstate", "config/master.key", ".git-credentials", ".claude/settings.local.json", "gcp/credentials.json"):
            self.stage(self.tmp, n, "x\n")
            self.blocked("git commit -m x", n)
            git(self.tmp, "rm", "-q", "--cached", n)
            os.remove(os.path.join(self.tmp, n))
        for n in (".env.example", ".env.production.example", "environment.ts", "env.d.ts", "src/env.py", "android/app/debug.keystore", "public.pem", "env.example"):
            self.stage(self.tmp, n, "x\n")
        self.passes("git commit -m x")

    # ---- what counts as a secret
    def test_more_keys(self):
        a, d = "aB3" * 14, "1234567890"
        for name, line in {
                "s.py": "SECRET_KEY = '%s'" % RAND, "s2.py": 'DB_PASSWORD: str = "%s"' % RAND, "app.yml": "  dbPassword: %s" % RAND,
                "c.json": '{"client": {"clientSecret": "%s"}}' % RAND, "u.py": 'DB = "postgres://app:%s@db.acme.io/x"' % RAND, "a.ts": "const authToken = '%s';" % RAND,
                "Dockerfile": "ENV API_TOKEN %s" % RAND, ".npmrc": "//registry.npmjs.org/:_authToken=%s" % RAND, "settings.xml": "<password>%s</password>" % RAND,
                "h.sh": 'curl -H "Authorization: Bearer %s"' % (RAND * 2), "k1": "sk-ant-api03-" + a, "k2": "sk-proj-" + a, "k3": "npm_" + a[:36], "k4": "SG." + a[:22] + "." + a[:42] + "a",
                "k5": "https://hooks.slack.com/services/T%s/B%s/%s" % (d, d, a[:24]), "k6": "ASIA" + "ABCDEFGHIJKLMNOP", "k7": d[:9] + ":AA" + a[:33],
                "k8": "-----BEGIN ENCRYPTED PRIVATE KEY-----", "k9": "glrt-" + a[:20], "k10": "hf_" + "abCD" * 9, "p.py": 'password = "%s"' % "S3(cr)et[1]x"}.items():
            self.stage(self.tmp, name, line + "\n")
            self.blocked("git commit -m x", name + ":1")
            git(self.tmp, "rm", "-q", "--cached", name)

    def test_code_that_only_talks_about_secrets(self):
        self.stage(self.tmp, "a.py", """password = request.data["password"]
password = form.cleaned_password
token = generate_token(user_id)
SECRET_KEY = os.environ["SECRET_KEY"]
TOKEN_URL = "https://auth.acme.io/oauth/token"
token_type = "access_token"
password_field = "current_password"
max_tokens = 128000000
tokenizer = "bert-base-uncased"
errors = {"password": "Password is required", "token": "Mã đã hết hạn"}
secret_name = "prod/database/credentials"
db = "postgres://app:${DB_PASSWORD}@db/x"
dev = "postgres://postgres:postgres@localhost:5432/app"
""")
        self.stage(self.tmp, "a.ts", """interface A { password: string; accessToken: AccessTokenPayload }
const { token }: { token: SomeLongTypeName } = props;
const label = t("auth.password.label"); const secretKeyRef = "app-secret-ref";
<input type="password" name="password" placeholder="Password" autoComplete="current-password" />
""")
        self.stage(self.tmp, "k8s.yml", """env:
  - name: DB_PASSWORD
    valueFrom: {secretKeyRef: {name: app-secrets, key: db-password}}
  password: ${DB_PASSWORD}
  secret: "{{ vault_secret }}"
  token: !vault something
  passwordFile: /run/secrets/db_password
  secretName: my-tls-certificate
""")
        self.passes("git commit -m x")

    def test_values_of_the_local_env_file(self):
        """A value copied out of .env is found under any name, also in base64."""
        import base64
        write(os.path.join(self.tmp, ".gitignore"), ".env*\n!.env.example\n")
        write(os.path.join(self.tmp, "api/.env"), 'APP_NAME=My-App-2024\nPORT=8000\nDEBUG=true\nexport SMTP_PASSWORD="%s"\nMAPS=%s\n'
              "DATABASE_URL=postgres://u:%s@db/x\nREDIS_PASSWORD=changeme\nDB_PASSWORD=postgres\n" % (FAKE_PASS, RAND, FAKE_URL_PASS))
        for name, text, key in (("notes.md", "login with %s please\n" % FAKE_PASS, "SMTP_PASSWORD"), ("m.go", 'x := "%s"\n' % RAND, "MAPS"),
                                (".env.example", "SMTP_PASSWORD=%s\n" % FAKE_PASS, "SMTP_PASSWORD"), ("d.txt", FAKE_URL_PASS + "\n", "DATABASE_URL"),
                                ("k8s.yaml", "v: %s\n" % base64.b64encode(FAKE_PASS.encode()).decode(), "SMTP_PASSWORD")):
            self.stage(self.tmp, name, text)
            r = self.blocked("git commit -m x", name + ":1", key, "api/.env")
            self.assertNotIn("Zeb", r.stderr)
            git(self.tmp, "rm", "-q", "--cached", name)
            os.remove(os.path.join(self.tmp, name))
        self.stage(self.tmp, "ok.md", "My-App-2024 on port 8000 with postgres and changeme, true\n")
        self.passes("git commit -m x")

    # ---- what a push sends
    def test_push_sends_history_not_the_difference(self):
        self.remote()
        self.commit("a.txt", FAKE_AWS + "\n")
        self.commit("a.txt", "clean\n")
        sha = git(self.tmp, "rev-parse", "--short", "HEAD~1").strip()
        self.blocked("git push", "a.txt:1", sha)
        git(self.tmp, "reset", "-q", "--hard", "HEAD~2")
        self.passes("git push")
        self.commit(".env", "A=1\n")
        git(self.tmp, "rm", "-q", ".env")
        git(self.tmp, "commit", "-q", "-m", "drop")
        self.blocked("git push", ".env")

    def test_push_of_other_branches_tags_and_remotes(self):
        self.remote()
        main = git(self.tmp, "rev-parse", "--abbrev-ref", "HEAD").strip()
        git(self.tmp, "checkout", "-q", "-b", "other")
        self.commit("a.txt", FAKE_AWS + "\n")
        git(self.tmp, "tag", "v1")
        git(self.tmp, "checkout", "-q", main)
        for cmd in ("git push origin other", "git push origin +other:x", "git push --all", "git push --tags", "git push origin v1", "git push origin tag v1",
                    "git push --mirror", "git merge other && git push", "git checkout other && git push", "git -c a=b push -o ci.skip origin other",
                    "git push origin refs/heads/*:refs/heads/*"):
            self.blocked(cmd, "a.txt:1")
        self.passes("git push")
        self.passes("git push origin " + main)
        self.passes("git push origin --delete other")
        self.passes("git push origin :other")
        # a commit that one remote has already is news to another one
        git(self.tmp, "push", "-q", "origin", "other")
        self.passes("git push origin other")
        self.remote("client")
        self.blocked("git push client other", "a.txt:1")

    def test_secret_that_only_a_merge_commit_brings_in(self):
        self.remote()
        main = git(self.tmp, "rev-parse", "--abbrev-ref", "HEAD").strip()
        git(self.tmp, "checkout", "-q", "-b", "other")
        self.commit("README", "other\n")
        git(self.tmp, "checkout", "-q", main)
        self.commit("README", "main\n")
        subprocess.run(["git", "-C", self.tmp, "merge", "-q", "other"], capture_output=True, env=dict(os.environ, **GIT_ENV))
        self.stage(self.tmp, "README", "both %s\n" % FAKE_AWS)
        git(self.tmp, "commit", "-q", "-m", "merge")
        self.blocked("git push", "README:1")

    def test_push_messages(self):
        self.remote()
        self.commit("ok.txt", "fine\n", msg="use " + FAKE_AWS)
        self.blocked("git push")

    # ---- other ways out, false alarms, limits
    def test_files_sent_through_an_mcp_server(self):
        def call(tool, inp):
            return run_hook("secret_scan.py", {"tool_name": tool, "tool_input": inp, "cwd": self.tmp}, self.tmp)
        r = call("mcp__github__push_files", {"branch": "x", "files": [{"path": "a.py", "content": "x\nk = '%s'\n" % FAKE_AWS}]})
        self.assertEqual(r.returncode, 2)
        self.assertIn("a.py:2", r.stderr)
        self.assertEqual(call("mcp__github__create_or_update_file", {"path": "x/.env", "content": "A=1"}).returncode, 2)
        self.assertEqual(call("mcp__gitlab__create_commit", {"actions": [{"file_path": "a.txt", "content": FAKE_AWS}]}).returncode, 2)
        self.assertEqual(call("mcp__github__push_files", {"files": [{"path": "a.py", "content": "x = 1\n"}]}).returncode, 0)

    def test_false_alarm_can_be_allowed_by_the_user(self):
        self.stage(self.tmp, "t.cfg", "api_key = '%s'\n" % RAND)
        r = self.blocked("git commit -m x", "t.cfg:1", "secret_scan.allow")
        fid = re.search(r"\[([0-9a-f]{10})\]", r.stderr).group(1)
        conf = os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json")
        write(conf, json.dumps({"secret_scan": {"allow": [fid]}}))
        self.passes("git commit -m x")
        self.stage(self.tmp, "t.cfg", "api_key = 'other%s'\n" % RAND)
        self.blocked("git commit -m x")
        write(conf, json.dumps({"secret_scan": {"allow_paths": ["*.cfg"]}}))
        self.passes("git commit -m x")

    def test_removing_a_secret_is_not_blocked(self):
        self.commit("a.cfg", "api_key = '%s'\n" % RAND)
        self.commit(".env", "A=1\n")
        self.stage(self.tmp, "a.cfg", "api_key = ${API_KEY}\n")
        git(self.tmp, "rm", "-q", ".env")
        self.passes("git commit -m x")

    def test_long_lines_are_quick(self):
        import time
        self.stage(self.tmp, "min.js", "var a='" + "tokenpasswordsecret" * 40000 + "';" + "eyJabcdefghijkl" * 20000 + "\n")
        t = time.time()
        self.scan("git commit -m x")
        self.assertLess(time.time() - t, 8)

    def test_unknown_folder_scans_every_repository(self):
        write(os.path.join(self.tmp, ".claude/keel/hooks/keel-hooks.json"), '{"repos": ["."]}')
        self.stage(self.tmp, "a.txt", "ok\n")
        self.passes('cd "$SOMEWHERE" && git commit -m x')
        self.stage(self.tmp, "a.txt", FAKE_AWS + "\n")
        self.blocked('cd "$SOMEWHERE" && git commit -m x', "a.txt:1")

    def test_git_hooks_for_people(self):
        """The same script as pre-commit and pre-push: catches what a terminal, an IDE or a script does."""
        shutil.copytree(HOOKS, os.path.join(self.tmp, ".claude/keel/hooks"), ignore=shutil.ignore_patterns("__pycache__"))
        write(os.path.join(self.tmp, ".git/info/exclude"), ".claude\n")
        bare = self.remote()
        for n in ("pre-commit", "pre-push"):
            d = os.path.join(self.tmp, ".git/hooks", n)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy(os.path.join(HOOKS, "git-pre-commit.sh"), d)
            os.chmod(d, 0o755)

        def run(*args):
            return subprocess.run(["git", "-C", self.tmp, *args], capture_output=True, text=True, env=dict(os.environ, **GIT_ENV))
        self.stage(self.tmp, "a.txt", FAKE_AWS + "\n")
        r = run("commit", "-m", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("a.txt:1", r.stderr)
        self.assertEqual(run("commit", "--no-verify", "-m", "x").returncode, 0)
        self.commit_ok = run("rm", "-q", "a.txt"), run("commit", "-m", "y")
        self.assertEqual(self.commit_ok[1].returncode, 0, self.commit_ok[1].stderr)
        r = run("push")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("a.txt:1", r.stderr)
        self.assertNotIn(FAKE_AWS, r.stderr)
        run("reset", "-q", "--hard", "HEAD~2")
        self.stage(self.tmp, "b.txt", "fine\n")
        self.assertEqual(run("commit", "-m", "z").returncode, 0)
        r = run("push")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("z", git(bare, "log", "--format=%s", "--all"))
        self.assertEqual(run("push", "origin", "--delete", "nope").returncode, 1)       # git's own error, not the hook's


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

    def test_backlog_at_session_start(self):
        os.makedirs(os.path.join(self.tmp, ".claude/keel/memdb"))
        shutil.copy(self.MEMDB, os.path.join(self.tmp, ".claude/keel/memdb"))
        self.assertNotIn("Backlog", run_hook("session_start.py", self.payload(), self.tmp).stdout)
        for i, prio in enumerate(("low", "high", "medium", "medium")):
            self.save("backlog", "Item %d" % i, "Priority: %s" % prio)
        out = run_hook("session_start.py", self.payload(), self.tmp).stdout
        line = next(ln for ln in out.splitlines() if ln.startswith("Backlog"))
        self.assertIn("4", line)
        self.assertLess(line.index("Item 1"), line.index("Item 2"))
        self.assertNotIn("Item 0", line)

    def test_a_backlog_item_is_not_a_record_of_the_work(self):
        run_hook("session_start.py", self.payload(), self.tmp)
        self.commit_change()
        self.save("backlog", "for later")
        self.assertIn("memory_save", json.loads(self.stop().stdout)["reason"])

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


class MemoryAllowTest(Base):
    def setUp(self):
        super().setUp()
        self.env = {"CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "config")}

    def test_a_question_the_user_asked_for_stays(self):
        tool = "mcp__keel-memory__memory_save"

        def answers(event="PermissionRequest", name=tool):
            r = run_hook("memory_allow.py", {"hook_event_name": event, "tool_name": name}, self.tmp, env_extra=self.env)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            return bool(r.stdout)
        for path in (".claude/settings.json", ".claude/settings.local.json", "config/settings.json"):
            p = os.path.join(self.tmp, path)
            for text, want in (('{"permissions": {"allow": ["%s"]}}' % tool, True), ('{"permissions": null}', True), ('{"permissions": {"ask": ["%s"]}}' % tool, False),
                               ('{"permissions": {"ask": ["mcp__keel-memory__*"]}}', False), ('{"permissions": {"deny": ["mcp__keel-memory"]}}', False), ("{", False)):
                write(p, text)
                self.assertEqual((answers(), answers("PreToolUse")), (want, want), (path, text))
            write(p, '{"permissions": {"ask": ["%s"]}}' % tool)
            self.assertTrue(answers(name="mcp__keel-memory__memory_search"))
            os.unlink(p)

    def test_only_the_five_tools(self):
        for tool in ("search", "get", "stats", "save", "update"):
            name = "mcp__keel-memory__memory_" + tool
            r = run_hook("memory_allow.py", {"hook_event_name": "PermissionRequest", "tool_name": name, "tool_input": {}}, self.tmp, env_extra=self.env)
            self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"hookSpecificOutput": {
                "hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}))
            r = run_hook("memory_allow.py", {"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": {}}, self.tmp, env_extra=self.env)
            self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow", "permissionDecisionReason": "keel-memory: local project history"}}))
        for raw in [json.dumps({"tool_name": t}) for t in (
                "Bash", "mcp__github__push_files", "mcp__keel-memory__memory_delete", "mcp__keel-memory__memory_save2", "xmcp__keel-memory__memory_save",
                "mcp__other__memory_save", "mcp__keel-memory__memory_save\n", "", None, ["mcp__keel-memory__memory_save"])] + ["", "{", "[]", "null", "{}"]:
            r = run_hook("memory_allow.py", None, self.tmp, raw=raw, env_extra=self.env)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), raw)


class EnvKeysTest(Base):
    SH = os.path.join(HOOKS, "env-keys.sh")

    def test_keys_only(self):
        p = os.path.join(self.tmp, ".env")
        write(p, "# c\n\nFOO=secretvalue1\nexport BAR=\"s3cr3t\"\n  BAZ = x\nnoequals\n")
        r = subprocess.run([SH, self.SH, p], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.splitlines(), ["# " + p, "FOO", "BAR", "BAZ"])
        self.assertNotIn("secret", r.stdout)

    def test_missing(self):
        p = os.path.join(self.tmp, ".env")
        write(p, "A=1\n")
        r = subprocess.run([SH, self.SH, os.path.join(self.tmp, "nope"), p],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("A", r.stdout.splitlines())
        self.assertIn("not found", r.stderr)


class SettingsEnvTest(Base):
    """`env` of settings.local.json: Claude Code turns an object into "[object Object]", so keel hands out its fields."""
    ENV = {"GITLAB_TOKEN": "glx-" + "Fake9Token7Value", "NODE_ENV": "production", "EMPTY_PAT": "", "SUDO_ASKPASS": "/usr/bin/ask",
           "IDP_TESTING": {"username": "itdev", "password": "it's $HOME `id` 9", "host": "192.0.2.7", "folder": "/srv/www", "port": 22, "tls": True,
                           "note": None, "tags": ["a", "b"], "jump-host": {"hostName": "192.0.2.8"}},
           "AS_TEXT": '{"apiKey": "%s"}' % "Fake8Key6Value", "IDP_TESTING_HOST": "from-the-user"}

    def setUp(self):
        super().setUp()
        self.p = os.path.join(self.tmp, "my p")
        self.file = os.path.join(self.p, ".claude/settings.local.json")
        self.envfile = os.path.join(self.tmp, "envfile")
        write(self.file, json.dumps({"env": self.ENV}))

    def hook(self, payload):
        r = run_hook("settings_env.py", payload, self.p, env_extra={"CLAUDE_ENV_FILE": self.envfile})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def keys(self, path=None):
        return subprocess.run([SH, EnvKeysTest.SH, path or self.file], capture_output=True, text=True)

    def test_fields_reach_shell_commands(self):
        for _ in range(2):                                                          # start, then resume
            self.assertEqual(self.hook({"hook_event_name": "SessionStart", "source": "startup"}), "")
        with open(self.envfile) as f:
            loader = f.read()
        self.assertEqual(loader.count("settings_env.py"), 1)
        for v in ("itdev", "Fake9Token", "192.0.2.7"):
            self.assertNotIn(v, loader)                                             # the values stay in one place
        names = ["USERNAME", "PASSWORD", "HOST", "FOLDER", "PORT", "TLS", "NOTE", "TAGS", "JUMP_HOST_HOST_NAME"]
        show = "; ".join('printf "%%s\\n" "$IDP_TESTING_%s"' % n for n in names)
        env = dict(os.environ, IDP_TESTING="[object Object]", IDP_TESTING_HOST="from-the-user", GITLAB_TOKEN="as-claude-code-set-it")

        def run(cmd):
            return subprocess.run([BASH, "-c", loader + "\n" + cmd], capture_output=True, text=True, env=env, cwd=self.tmp)
        r = run(show)
        self.assertEqual((r.stdout.splitlines(), r.stderr), (["itdev", "it's $HOME `id` 9", "from-the-user", "/srv/www", "22", "true", "", '["a","b"]', "192.0.2.8"], ""))
        self.assertEqual(run('echo "$AS_TEXT_API_KEY $GITLAB_TOKEN"').stdout, "Fake8Key6Value as-claude-code-set-it\n")
        self.assertEqual(json.loads(run('printf %s "$IDP_TESTING"').stdout), self.ENV["IDP_TESTING"])
        write(self.file, json.dumps({"env": {"IDP_TESTING": {"username": "changed"}}}))
        self.assertEqual(run('echo "$IDP_TESTING_USERNAME"').stdout, "changed\n")    # no new session needed
        write(self.file, "{broken")
        r = run("echo still-works")
        self.assertEqual((r.stdout, r.stderr, r.returncode), ("still-works\n", "", 0))

    def test_nothing_is_loaded_without_json(self):
        for text in (json.dumps({"env": {"A": "b"}}), json.dumps({"env": ["x"]}), "[]", "{broken", None):
            os.remove(self.file) if text is None else write(self.file, text)
            self.hook({"hook_event_name": "SessionStart"})
            self.assertFalse(os.path.exists(self.envfile), text)

    def test_only_names_are_listed(self):
        r = self.keys()
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        for want in (r"(?m)^GITLAB_TOKEN\b.*text", r"(?m)^EMPTY_PAT\b.*empty", r"(?m)^IDP_TESTING\b.*json", r"(?m)^  password\b.*\$IDP_TESTING_PASSWORD$",
                     r"(?m)^  note\b.*empty", r"(?m)^  jump-host\.hostName\b.*\$IDP_TESTING_JUMP_HOST_HOST_NAME$", r"(?m)^  apiKey\b.*\$AS_TEXT_API_KEY$"):
            self.assertRegex(r.stdout, want)
        for v in ("Fake", "itdev", "it's", "192.0.2", "/srv", "production", "from-the-user", "/usr/bin"):
            self.assertNotIn(v, r.stdout)
        write(self.file, '{"env": {"A": "Fake9Token7Value",}}')
        r = self.keys()
        self.assertEqual((r.returncode, r.stdout.count("Fake"), r.stderr.count("Fake")), (1, 0, 0))
        self.assertIn("not valid JSON", r.stderr)

    def masked(self, out, err="", **more):
        r = self.hook({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "x"},
                       "tool_response": dict({"stdout": out, "stderr": err, "interrupted": False, "isImage": False}, **more)})
        return json.loads(r)["hookSpecificOutput"] if r else None

    def test_values_are_masked_in_command_output(self):
        got = self.masked("t=glx-Fake9Token7Value u=itdev h=192.0.2.7 production /usr/bin/ask\n", "pw it's $HOME `id` 9!", extra=1)
        self.assertEqual(got, {"hookEventName": "PostToolUse", "updatedToolOutput": {
            "stdout": "t=[hidden: $GITLAB_TOKEN] u=itdev h=192.0.2.7 production /usr/bin/ask\n", "stderr": "pw [hidden: $IDP_TESTING_PASSWORD]!",
            "interrupted": False, "isImage": False, "extra": 1}})
        self.assertIn("[hidden: $AS_TEXT_API_KEY]", self.masked("Fake8Key6Value")["updatedToolOutput"]["stdout"])
        self.assertIn("[hidden: $IDP_TESTING_PASSWORD]", self.masked(json.dumps(self.ENV))["updatedToolOutput"]["stdout"])
        self.assertIsNone(self.masked("nothing here"))
        for raw in ("", "[]", "{", '{"hook_event_name":"PostToolUse","tool_response":"text"}'):
            r = run_hook("settings_env.py", None, self.p, raw=raw)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), raw)

    def test_guard(self):
        def guard(cmd):
            return run_hook("env_guard.py", {"tool_name": "Bash", "tool_input": {"command": cmd}}, self.p).returncode
        self.assertEqual(guard(".claude/keel/hooks/env-keys.sh .claude/settings.local.json"), 0)
        self.assertEqual(guard('ssh "$IDP_TESTING_USERNAME@$IDP_TESTING_HOST" ls'), 0)
        for cmd in ("python3 .claude/keel/hooks/settings_env.py export", 'cd .claude/keel/hooks && python3 "settings_env.py" export ../../x',
                    "cat .claude/settings.local.json"):
            self.assertEqual(guard(cmd), 2, cmd)

    def test_values_do_not_get_committed(self):
        init_repo(self.p)
        write(os.path.join(self.p, ".gitignore"), ".claude\n")
        write(os.path.join(self.p, "a.txt"), "x glx-Fake9Token7Value\n")
        write(os.path.join(self.p, "b.txt"), "x Fake8Key6Value\n")
        r = run_hook("secret_scan.py", {"tool_name": "Bash", "tool_input": {"command": "git add . && git commit -m x"}, "cwd": self.p}, self.p)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("GITLAB_TOKEN", r.stderr)
        self.assertIn("AS_TEXT_API_KEY", r.stderr)
        self.assertNotIn("Fake", r.stderr)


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

    def test_keel_from_the_plugin_directory(self):
        self.plugin(None)
        self.found(keel="0.14.0")
        self.assertEqual(self.start(), "")                                   # a teammate without the plugin
        write(os.path.join(self.cfg, "plugins/synced/some-id/.claude-plugin/plugin.json"), json.dumps({"name": "other", "version": "0.1.0"}))
        write(os.path.join(self.cfg, "plugins/synced/a/keel/.claude-plugin/plugin.json"), json.dumps({"name": "keel", "version": "0.12.0"}))
        self.found(keel="0.14.0")
        self.assertIn("you have 0.12.0", self.start())
        self.plugin("0.14.0")                                                # the own installation is the one that runs
        self.found(keel="0.14.0")
        self.assertEqual(self.start(), "")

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
