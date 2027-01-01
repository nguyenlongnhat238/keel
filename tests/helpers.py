"""What the tests need to run on Windows as well."""
import gc
import os
import shutil
import stat
import sys
from pathlib import Path


def git_bash(name):
    """sh or bash. On Windows the ones that come with git: the first `bash` on PATH can be the start of WSL."""
    if os.name == "nt":
        top = os.path.dirname(os.path.dirname(shutil.which("git")))
        for d in (top, os.path.dirname(top)):
            if os.path.isfile(os.path.join(d, "bin", name + ".exe")):
                return os.path.join(d, "bin", name + ".exe")
    return shutil.which(name)


SH, BASH = git_bash("sh"), git_bash("bash")
# the programs of the system, without what else is installed (graphify, gitleaks, uv)
SYSTEM_PATH = os.pathsep.join([os.path.dirname(shutil.which("git")), os.path.join(os.environ.get("SystemRoot", ""), "System32")]
                              if os.name == "nt" else ["/usr/bin", "/bin"])


def rmtree(path, ignore_errors=False):
    """Git writes its objects read-only, which Windows does not delete; and it keeps files that are still open."""
    def again(remove, name, _):
        try:
            os.chmod(name, stat.S_IWRITE)
            remove(name)
        except PermissionError:
            pass  # tools/test.py removes the folder of the whole run
    gc.collect()
    shutil.rmtree(path, ignore_errors, again if os.name == "nt" else None)


def program(folder, name, text):
    """A stand-in for an installed program; its first line says what runs it. Windows starts it through a .cmd file."""
    p = Path(folder) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    p.chmod(0o755)
    if os.name == "nt":
        run = SH if text.startswith("#!/bin/sh") else sys.executable
        (p.parent / (name + ".cmd")).write_text(f'@"{run}" "{p}" %*\n', encoding="utf-8")
    return p
