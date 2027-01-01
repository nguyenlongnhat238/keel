#!/usr/bin/env python3
"""Run the tests in parallel, one process per test class or part of one.

    python3 tools/test.py                 all of them
    python3 tools/test.py EnvGuard tidy   only tests whose name contains one of the words
    python3 tools/test.py -j 2            two processes at a time (default: one per processor)

Ends with exit code 1 when a test fails, or when fewer tests ran than were found.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1] / "tests"
PART = 4  # tests per process: starting one costs about 0.2 s, and a class of 30 tests must not run alone at the end


def found(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from found(t)
        else:
            yield t.id()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("words", nargs="*")
    p.add_argument("--shard", default="1/1", metavar="N/M", help="only the N-th of M parts, to spread the tests over machines")
    p.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2)
    a = p.parse_args()
    sys.dont_write_bytecode = True
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(TESTS))
    ids = [i for i in found(unittest.defaultTestLoader.discover(str(TESTS))) if not a.words or any(w in i for w in a.words)]
    if not ids:
        sys.exit("no test matches")
    groups = {}
    for i in ids:
        groups.setdefault(i.rsplit(".", 1)[0], []).append(i)
    jobs = sorted((g[k:k + PART] for g in groups.values() for k in range(0, len(g), PART)), key=len, reverse=True)
    n, m = map(int, a.shard.split("/"))
    jobs = jobs[n - 1::m]
    ids = [i for part in jobs for i in part]
    shm = Path("/dev/shm")  # in memory: the tests write thousands of small files
    tmp = tempfile.mkdtemp(prefix="keel-tests-", dir=str(shm) if shm.is_dir() and os.access(str(shm), os.W_OK) else None)
    tmp = os.path.realpath(tmp)
    env = dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")

    def run(part):
        r = subprocess.run([sys.executable, "-m", "unittest", *part], cwd=str(TESTS), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = r.stdout.decode("utf-8", "replace")
        m = re.search(r"Ran (\d+) test", out)
        return r.returncode, int(m.group(1)) if m else 0, out

    start, ran, failed = time.time(), 0, 0
    try:
        with ThreadPoolExecutor(max(1, a.jobs)) as pool:
            for code, n, out in pool.map(run, jobs):
                ran += n
                if code:
                    failed += 1
                    print(out, flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = not failed and ran == len(ids)
    print(f"{'OK' if ok else 'FAILED'}: ran {ran} of {len(ids)} tests in {time.time() - start:.0f} s")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
