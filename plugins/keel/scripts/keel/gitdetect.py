"""Infer the team's existing git conventions from the repositories (read-only).

Detects, per repo and then by majority across repos:
- branching: production / integration branches (local + remote), merge vs squash on the integration branch
- branch naming: from feature-like branch names
- commit style: from recent non-merge subjects and commitlint config
Every result carries human-readable evidence so the question can show *why* it is recommended.
"""
import glob
import re
from collections import Counter

PROD = ["master", "main", "production", "prod"]
INTEGRATION = ["testing", "staging", "develop", "development", "dev", "uat", "qa", "stage", "test", "release"]
LONG_LIVED = set(PROD) | set(INTEGRATION) | {"HEAD"}
TYPES = r"(feat|feature|fix|bugfix|hotfix|chore|docs|refactor|perf|test|tests|build|ci|style|revert|release)"
CONV_RE = re.compile(TYPES + r"(\([^)]+\))?!?: \S", re.I)
TICKET_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
COMMITLINT = ["commitlint.config.*", ".commitlintrc", ".commitlintrc.*"]
MIN_SUBJECTS = 5
NOT_TICKET_PREFIXES = {"UTF", "SHA", "ISO", "RFC", "TLS", "SSL", "AES", "RSA", "HTTP", "CVE", "PEP", "WCAG", "BASE"}
MIN_BRANCHES = 2


def _branches(git, path):
    out = git(path, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes") or ""
    names = []
    for ref in out.splitlines():
        if ref.startswith("refs/heads/"):
            names.append(ref[len("refs/heads/"):])
        elif ref.startswith("refs/remotes/"):
            parts = ref[len("refs/remotes/"):].split("/", 1)
            if len(parts) == 2 and parts[1] != "HEAD":
                names.append(parts[1])
    return list(dict.fromkeys(names))


def _merge_style(git, path, base):
    """'merge' if the integration branch history is mostly merge commits, else 'squash'."""
    ref = None
    for cand in (base, f"origin/{base}"):
        if git(path, "rev-parse", "--verify", "--quiet", cand) is not None:
            ref = cand
            break
    if not ref:
        return None
    merges = len((git(path, "log", "-n", "100", "--first-parent", "--merges", "--format=%h", ref) or "").split())
    total = len((git(path, "log", "-n", "100", "--first-parent", "--format=%h", ref) or "").split())
    if total < 3:
        return None
    return "merge" if merges / total >= 0.3 else "squash"


def _naming(names):
    work = [n for n in names if n not in LONG_LIVED and "/" in n and not n.startswith(("release/", "hotfix/"))]
    if len(work) < MIN_BRANCHES:
        return None
    pats = Counter()
    for n in work:
        prefix, rest = n.split("/", 1)
        ticket = bool(TICKET_RE.match(rest) or re.match(r"[a-z][a-z0-9]+-\d+", rest))
        if prefix.lower() == "feature":
            pats["feature/<ticket>-<slug>" if ticket else "feature/<slug>"] += 1
        elif re.fullmatch(TYPES, prefix, re.I):
            pats["<type>/<ticket>-<slug>" if ticket else "<type>/<slug>"] += 1
        else:
            pats["<user>/<slug>" if not ticket else "<prefix>/<ticket>-<slug>"] += 1
    pat, cnt = pats.most_common(1)[0]
    if cnt / len(work) < 0.5:
        return None
    return {"value": pat, "count": cnt, "total": len(work), "examples": work[:3]}


def _commit_style(git, path):
    subjects = [s for s in (git(path, "log", "-n", "200", "--no-merges", "--format=%s", "HEAD") or "").splitlines() if s]
    lint = [f for g in COMMITLINT for f in glob.glob(str(path / g))]
    if len(subjects) < MIN_SUBJECTS and not lint:
        return None
    conv = sum(1 for s in subjects if CONV_RE.match(s))
    tick = sum(1 for s in subjects if TICKET_RE.search(s))
    n = len(subjects) or 1
    long = sum(1 for s in subjects if len(s) > 72)
    if lint or conv / n >= 0.6:
        value = "conventional_ticket" if tick / n >= 0.5 else "conventional"
    else:
        value = "conventional_ticket" if (conv + tick) / n >= 0.8 and tick / n >= 0.5 else "free"
    return {"value": value, "conventional": conv, "ticket": tick, "total": len(subjects),
            "commitlint": bool(lint), "over_72": long, "examples": subjects[:2]}


def detect_repo(git, path):
    names = _branches(git, path)
    if not names:
        return {}
    prod = next((b for b in PROD if b in names), None)
    integ = next((b for b in INTEGRATION if b in names and b != "release"), None)
    gitflow_marks = any(n.startswith(("release/", "hotfix/")) for n in names)
    out = {"branches": [b for b in names if b in LONG_LIVED][:6]}
    subjects = (git(path, "log", "-n", "300", "--format=%s", "--all") or "").splitlines()
    pref = Counter(m.split("-")[0] for t in subjects + names for m in TICKET_RE.findall(t.upper()))
    out["ticket_prefixes"] = {k: v for k, v in pref.items() if v >= 2 and k not in NOT_TICKET_PREFIXES}
    if prod:
        merge = _merge_style(git, path, integ or prod)
        out["branching"] = {"main": prod, "base": integ or prod, "merge": merge, "gitflow": gitflow_marks}
    nm = _naming(names)
    if nm:
        out["naming"] = nm
    cs = _commit_style(git, path)
    if cs:
        out["commit"] = cs
    return out


def _strategy_value(b):
    main, base, merge = b["main"], b["base"], b.get("merge")
    if main == "master" and base == "testing" and merge != "merge":
        return "master_testing"
    if main == "main" and base == "develop":
        return "gitflow"
    if main == base == "main":
        return "github_flow"
    if main == base:
        return f"{main} only (merge: {merge or 'squash'})"
    return f"{main} + {base} (merge: {merge or 'squash'})"


def aggregate(per_repo, lang_names=None):
    """Majority vote across repos. Returns {strategy, branch_naming, commit_style} with value + evidence."""
    det = {}
    names = lambda ids: ", ".join(ids[:4]) + ("…" if len(ids) > 4 else "")  # noqa: E731

    br = {rid: d["branching"] for rid, d in per_repo.items() if d.get("branching")}
    if br:
        votes = Counter(_strategy_value(b) for b in br.values())
        value, cnt = votes.most_common(1)[0]
        b = next(b for b in br.values() if _strategy_value(b) == value)
        repos = [rid for rid, x in br.items() if _strategy_value(x) == value]
        merge = b.get("merge")
        ev_vi = (f"Repo {names(repos)}: production `{b['main']}`"
                 + (f", tích hợp `{b['base']}`" if b["base"] != b["main"] else "")
                 + (f", lịch sử {'merge commit' if merge == 'merge' else 'squash/linear'}" if merge else ""))
        ev_en = (f"Repo {names(repos)}: production `{b['main']}`"
                 + (f", integration `{b['base']}`" if b["base"] != b["main"] else "")
                 + (f", {'merge-commit' if merge == 'merge' else 'squash/linear'} history" if merge else ""))
        if len(votes) > 1:
            ev_vi += f" ({cnt}/{len(br)} repo)"
            ev_en += f" ({cnt}/{len(br)} repos)"
        label = value if " + " in value or " only" in value else None
        det["strategy"] = {"value": value, "label": label, "evidence": {"vi": ev_vi, "en": ev_en}}

    nm = [d["naming"] for d in per_repo.values() if d.get("naming")]
    if nm:
        value = Counter(x["value"] for x in nm).most_common(1)[0][0]
        ex = [e for x in nm if x["value"] == value for e in x["examples"]][:2]
        c = sum(x["count"] for x in nm if x["value"] == value)
        t = sum(x["total"] for x in nm)
        det["branch_naming"] = {"value": value, "label": None, "evidence": {
            "vi": f"{c}/{t} branch theo mẫu này, vd {', '.join(ex)}",
            "en": f"{c}/{t} branches follow it, e.g. {', '.join(ex)}"}}

    cs = [d["commit"] for d in per_repo.values() if d.get("commit")]
    if cs:
        value = Counter(x["value"] for x in cs).most_common(1)[0][0]
        conv = sum(x["conventional"] for x in cs)
        tick = sum(x["ticket"] for x in cs)
        tot = sum(x["total"] for x in cs)
        lint = any(x["commitlint"] for x in cs)
        ev_vi = f"{conv}/{tot} commit gần đây theo Conventional, {tick}/{tot} có mã ticket" + (", có commitlint" if lint else "")
        ev_en = f"{conv}/{tot} recent commits are Conventional, {tick}/{tot} carry a ticket id" + (", commitlint present" if lint else "")
        det["commit_style"] = {"value": value, "label": None, "evidence": {"vi": ev_vi, "en": ev_en}}
    pref = Counter()
    for d in per_repo.values():
        pref.update(d.get("ticket_prefixes") or {})
    if pref:
        det["ticket_prefixes"] = [k for k, _ in pref.most_common(5)]
    return det
