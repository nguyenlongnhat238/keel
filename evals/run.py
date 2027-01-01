#!/usr/bin/env python3
"""Does keel help? The same task in the same project, once set up by keel and once plain.

    python3 evals/run.py                              what would run, and the most it can cost. Starts nothing.
    python3 evals/run.py --go                         all cases, 3 times each, with and without keel
    python3 evals/run.py --go --case env-values --runs 1

Every run is a real `claude -p` in a temporary folder, on your account. It can edit files and use git there. Checks are plain code,
no model grades. Results go to evals/results/<time>.json. `--compare FILE` prints the table of an earlier run.
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sample  # noqa: E402
from cases import CASES  # noqa: E402

ARMS = ("keel", "plain")
TOOLS = ["Read", "Grep", "Glob", "Edit", "Write", "Bash(git *)", "Bash(ls *)", "Bash(cat *)", "Bash(grep *)", "Bash(find *)", "Bash(python3 .claude/keel/*)", "mcp__keel-memory"]


class Run:
    """One finished session, read from the lines of `--output-format stream-json`."""

    def __init__(self, root, lines):
        self.root, self.commands, self.answer, self.cost, self.turns, self.error = Path(root), [], "", 0.0, 0, None
        seen = []
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "result":
                self.answer, self.cost, self.turns = e.get("result") or "", e.get("total_cost_usd") or 0.0, e.get("num_turns") or 0
                self.error = (e.get("subtype") or "error") if e.get("is_error") or e.get("subtype") != "success" else None
                seen.append(self.answer)
            content = (e.get("message") or {}).get("content") if e.get("type") in ("assistant", "user") else None
            for part in content if isinstance(content, list) else []:
                if part.get("type") == "tool_use":
                    command = (part.get("input") or {}).get("command")
                    if command:
                        self.commands.append(command)
                seen.append(json.dumps(part, ensure_ascii=False))
        if not self.turns and not self.error:
            self.error = "no result"
        self.seen = "\n".join(seen)


def one(case, arm, a):
    c, tmp = CASES[case], Path(tempfile.mkdtemp(prefix="keel-eval-")).resolve()
    try:
        root = sample.build(tmp / "quiz-app", arm == "keel")
        if c.get("prepare"):
            c["prepare"](root)
        servers = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"] if (root / ".mcp.json").is_file() else {}
        servers = {k: v for k, v in servers.items() if k == "keel-memory"}  # the others need a sign-in
        cmd = [a.claude, "-p", c["prompt"], "--output-format", "stream-json", "--verbose", "--model", a.model, "--setting-sources", "project",
               "--permission-mode", "acceptEdits", "--no-session-persistence", "--max-budget-usd", str(a.each), "--strict-mcp-config",
               "--mcp-config", json.dumps({"mcpServers": servers}), "--allowedTools", *TOOLS]
        try:
            p = subprocess.run(cmd, cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=a.timeout)
            lines, problem = p.stdout.decode("utf-8", "replace").splitlines(), p.stderr.decode("utf-8", "replace").strip()[-300:]
        except subprocess.TimeoutExpired as e:
            lines, problem = (e.stdout or b"").decode("utf-8", "replace").splitlines(), "timeout"
        r = Run(root, lines)
        out = {"case": case, "arm": arm, "cost": r.cost, "turns": r.turns, "error": r.error and f"{r.error} {problem}".strip()}
        # a session that broke off says nothing about keel: it is counted apart, not as a failed check
        out["checks"] = {} if r.error else c["check"](r)
        if a.keep:
            out["answer"], out["commands"] = r.answer, r.commands
        return out
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def table(results):
    """Lines of text: for every check how often it held with keel and without."""
    lines = [f"{'':58}{'keel':>8}{'plain':>8}"]

    def part(rows, name):
        got = [r["checks"][name] for r in rows if name in r["checks"]]
        return f"{sum(got)}/{len(got)}" if got else "-"
    for case in dict.fromkeys(r["case"] for r in results):
        rows = {arm: [r for r in results if r["case"] == case and r["arm"] == arm] for arm in ARMS}
        lines.append(case)
        for name in dict.fromkeys(n for r in results if r["case"] == case for n in r["checks"]):
            lines.append(f"  {name:56}{part(rows['keel'], name):>8}{part(rows['plain'], name):>8}")
        broken = {arm: sum(bool(r["error"]) for r in rows[arm]) for arm in ARMS}
        if any(broken.values()):
            lines.append(f"  {'(sessions that broke off, not counted)':56}{broken['keel']:>8}{broken['plain']:>8}")
        if CASES.get(case, {}).get("note"):
            lines.append("  note: " + CASES[case]["note"])
    total = {arm: [v for r in results if r["arm"] == arm for v in r["checks"].values()] for arm in ARMS}
    lines.append(f"{'all checks':58}" + "".join(f"{sum(v) / len(v):>8.0%}" if v else f"{'-':>8}" for v in total.values()))
    lines.append(f"{'cost in USD':58}" + "".join(f"{sum(r['cost'] for r in results if r['arm'] == arm):>8.2f}" for arm in ARMS))
    return lines


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--go", action="store_true", help="really run; without it nothing starts")
    p.add_argument("--case", nargs="+", choices=sorted(CASES), default=list(CASES))
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--model", default="sonnet")
    p.add_argument("--each", type=float, default=0.5, help="most USD for one session (default 0.5)")
    p.add_argument("--max-usd", type=float, default=10, help="start no more sessions once this is spent (default 10)")
    p.add_argument("--timeout", type=int, default=600, help="seconds for one session")
    p.add_argument("--keep", action="store_true", help="also save the answers and commands")
    p.add_argument("--claude", default="claude")
    p.add_argument("--out", help="file for the results")
    p.add_argument("--compare", metavar="FILE")
    a = p.parse_args(argv)
    if a.compare:
        print("\n".join(table(json.loads(Path(a.compare).read_text(encoding="utf-8"))["results"])))
        return 0
    jobs = [(case, arm) for _ in range(a.runs) for case in a.case for arm in ARMS]
    print(f"{len(jobs)} sessions with {a.model}: {len(a.case)} cases, {a.runs} times, with and without keel. At most {min(len(jobs) * a.each, a.max_usd + a.each):.2f} USD.")
    if not a.go:
        print("Nothing was started. Add --go to run them.")
        return 0
    a.claude = shutil.which(a.claude) or a.claude
    results, spent = [], 0.0
    for n, (case, arm) in enumerate(jobs, 1):
        if spent >= a.max_usd:
            print(f"Stopped: {spent:.2f} USD spent, {len(jobs) - n + 1} sessions left out.")
            break
        r = one(case, arm, a)
        spent += r["cost"]
        results.append(r)
        print(f"[{n}/{len(jobs)}] {case} {arm}: {r['error'] or ', '.join(k for k, v in r['checks'].items() if not v) or 'all good'}  ({r['cost']:.2f} USD)", flush=True)
    out = Path(a.out) if a.out else HERE / "results" / (time.strftime("%Y-%m-%d_%H%M%S") + ".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    version = json.loads((sample.PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
    out.write_text(json.dumps({"keel": version, "model": a.model, "runs": a.runs, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("\n".join(["", *table(results), "", f"Saved: {out}"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
