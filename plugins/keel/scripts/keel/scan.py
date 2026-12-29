"""Read-only project scan: repos, stacks, docker, CI, remotes, env files, existing Claude config."""
import configparser
import glob
import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from . import docsrc, gitdetect, legacy
from .util import TEMPLATES, read_json, read_text, slug_id

SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", ".venv", "venv", "__pycache__", "target",
             ".claude", ".idea", ".vscode", ".next", ".nuxt", "coverage", ".cache", ".gradle", "bin", "obj",
             ".dart_tool", ".pytest_cache", ".mypy_cache", ".tox", "Pods"}
MAX_DEPTH = 3
WORKSPACE_MARKERS = ["pnpm-workspace.yaml", "nx.json", "turbo.json", "lerna.json", "go.work", "rush.json"]
CI_MARKERS = {".github/workflows": "github-actions", ".gitlab-ci.yml": "gitlab-ci", "Jenkinsfile": "jenkins",
              "bitbucket-pipelines.yml": "bitbucket", "azure-pipelines.yml": "azure", ".circleci": "circleci"}
DOCKER_GLOBS = ["Dockerfile", "Dockerfile.*", "*.Dockerfile", "docker-compose*.yml", "docker-compose*.yaml",
                "compose.yml", "compose.yaml", "compose.*.yml", "compose.*.yaml"]
TOOLS = ["git", "gh", "glab", "gitleaks", "docker", "node", "npx", "pnpm", "yarn", "bun", "uv", "go",
         "java", "dotnet", "composer", "flutter", "python3", "py"]


def load_stacks():
    stacks = []
    for f in sorted((TEMPLATES / "stacks").glob("*.json")):
        stacks.append(read_json(f))
    return stacks


def _git(path, *args):
    if not shutil.which("git"):
        return None
    try:
        r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _host_kind(url):
    if not url:
        return None, None
    m = re.match(r"^(?:[\w+]+://)?(?:[^@/]+@)?([^:/]+)[:/]", url)
    host = m.group(1).lower() if m else None
    if not host:
        return None, None
    if "github" in host:
        return host, "github"
    if "gitlab" in host:
        return host, "gitlab"
    if "bitbucket" in host:
        return host, "bitbucket"
    if "azure" in host or "visualstudio" in host:
        return host, "azure"
    return host, "other"


def _first_glob(base, pattern):
    hits = sorted(glob.glob(str(base / pattern)))
    return hits[0] if hits else None


def _pkg_deps(repo):
    data = read_json_safe(repo / "package.json")
    if not isinstance(data, dict):
        return set(), {}
    deps = set((data.get("dependencies") or {}).keys()) | set((data.get("devDependencies") or {}).keys())
    return deps, data.get("scripts") or {}


def read_json_safe(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def detect_stacks(repo, stacks):
    deps, _ = _pkg_deps(repo)
    matched = []
    for st in stacks:
        d = st.get("detect", {})
        if not any(_first_glob(repo, p) for p in d.get("files_any", [])):
            continue
        if d.get("package_deps_any") and not deps.intersection(d["package_deps_any"]):
            continue
        fca = d.get("file_contains_any")
        if fca:
            ok = False
            for rule in fca:
                for hit in sorted(glob.glob(str(repo / rule["file"]))):
                    txt = (read_text(hit) or "").lower()
                    if any(s.lower() in txt for s in rule["any"]):
                        ok = True
                        break
                if ok:
                    break
            if not ok:
                continue
        matched.append(st)
    matched.sort(key=lambda s: -s.get("priority", 0))
    return matched


def detect_pm(repo, stack):
    for pm in stack.get("package_managers", []):
        lf = pm.get("lockfile")
        if lf and _first_glob(repo, lf):
            return pm["id"]
    pms = stack.get("package_managers") or []
    return pms[0]["id"] if pms else None


def pmx(pm):
    return {"pnpm": "pnpm dlx", "yarn": "yarn dlx", "bun": "bunx"}.get(pm, "npx")


def fill(cmd, pm):
    if cmd is None:
        return None
    return cmd.replace("{{pm}}", pm or "").replace("{{pmx}}", pmx(pm))


# the default test script of `npm init`: it runs nothing, and with `exit 0` it even looks like a passing test
PLACEHOLDER = re.compile(r"""^\s*echo\s+[\\"']*[^"'&|;]*\bno tests? specified\b[^"'&|;]*[\\"']*\s*(?:(?:&&|;)\s*exit\s+\d+)?\s*$""", re.I)


def package_scripts(repo):
    return {k: v for k, v in _pkg_deps(repo)[1].items() if not PLACEHOLDER.match(str(v))}


def repo_commands(repo, stack, pm):
    cmds = {}
    if stack:
        for k, v in (stack.get("commands") or {}).items():
            cmds[k] = fill(v, pm)
    scripts = package_scripts(repo)
    if _pkg_deps(repo)[1]:
        runner = pm or "npm"
        for k in ("dev", "build", "test", "lint", "format"):
            if k in scripts:
                cmds[k] = f"{runner} test" if k == "test" else f"{runner} run {k}"
            else:
                cmds[k] = None  # package.json is the source of truth for JS scripts
    return {k: v for k, v in cmds.items() if v}


def _remote(repo):
    url = _git(repo, "remote", "get-url", "origin")
    if url is None:
        cfg = repo / ".git" / "config"
        if cfg.is_file():
            cp = configparser.ConfigParser(strict=False)
            try:
                cp.read(cfg, encoding="utf-8")
                url = cp.get('remote "origin"', "url", fallback=None)
            except configparser.Error:
                url = None
    # never leak credentials embedded in URLs
    if url:
        url = re.sub(r"//[^@/]+@", "//", url)
    return url


def remote_branches(repo):
    """{branch: ["origin/branch", ...]} as of the last fetch; origin first. A remote's name may itself contain a slash."""
    names = sorted((_git(repo, "remote") or "").split(), key=lambda r: (r != "origin", r))
    refs = (_git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes") or "").split()
    out = {}
    for name in names:
        head = f"refs/remotes/{name}/"
        for ref in refs:
            if ref.startswith(head) and ref != head + "HEAD":
                out.setdefault(ref[len(head):], []).append(f"{name}/{ref[len(head):]}")
    return out


NOT_CODE = re.compile(r"^(readme|license|licence|changelog|contributing|code_of_conduct|security|notice|authors)(\..*)?$"
                      r"|^\.(git|gitignore|gitattributes|gitmodules|editorconfig|github|gitlab|gitlab-ci\.yml|vscode|idea"
                      r"|claude|DS_Store|mcp\.json)$|^(docs?|\.claude(\.bk.*)?|CLAUDE(\.local)?\.md|AGENTS\.md)$", re.I)


def has_code(path):
    """False for a repo that holds only README/LICENSE/docs/CI files: there is nothing to derive conventions from."""
    try:
        return any(not NOT_CODE.match(e.name) for e in os.scandir(path))
    except OSError:
        return False


def scan_repo(root, path, stacks, kind):
    rel = os.path.relpath(path, root)
    name = Path(path).name if rel != "." else Path(root).name
    matched = detect_stacks(path, stacks)
    primary = matched[0] if matched else None
    pm = detect_pm(path, primary) if primary else None
    url = _remote(path)
    host, host_kind = _host_kind(url)
    branches = (_git(path, "branch", "--format=%(refname:short)") or "").split()
    lint = []
    if primary:
        for g in primary.get("lint_configs", []):
            lint += [os.path.basename(h) for h in glob.glob(str(path / g))]
    return {
        "id": slug_id(name if rel != "." else "root"),
        "name": name,
        "path": rel,
        "git_kind": kind,
        "stack": primary["id"] if primary else None,
        "stack_name": primary["name"] if primary else None,
        "language": primary.get("language") if primary else None,
        "role_hint": primary.get("role") if primary else None,
        "stacks_matched": [s["id"] for s in matched],
        "has_code": bool(primary) or has_code(path),
        "package_manager": pm,
        "commands": repo_commands(path, primary, pm),
        "lint_configs": sorted(set(lint)),
        "workspace": [m for m in WORKSPACE_MARKERS if (path / m).exists()],
        "remote_url": url,
        "remote_host": host,
        "remote_kind": host_kind,
        "branches": branches,
        "remote_branches": remote_branches(path),
        "current_branch": _git(path, "rev-parse", "--abbrev-ref", "HEAD"),
        "has_commits": _git(path, "rev-parse", "--verify", "HEAD") is not None,
        "git_user_local": bool(_git(path, "config", "--local", "user.email")),
        "has_readme": any((path / n).exists() for n in ("README.md", "README", "readme.md", "README.rst")),
        "submodules": _submodules(path),
        "git_conventions": gitdetect.detect_repo(_git, path),
    }


def _submodules(path):
    gm = path / ".gitmodules"
    if not gm.is_file():
        return []
    return re.findall(r"^\s*path\s*=\s*(.+?)\s*$", read_text(gm) or "", re.M)


def find_repos(root):
    """Return list of (path, kind). kind: dir (normal) | file (worktree/submodule)."""
    root = Path(root)
    root_is_repo = (root / ".git").exists()
    repos, nested = [], []
    if root_is_repo:
        repos.append((root, "dir" if (root / ".git").is_dir() else "file"))

    def walk(d, depth):
        if depth > MAX_DEPTH:
            return
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if not e.is_dir(follow_symlinks=False) or e.name in SKIP_DIRS:
                continue
            p = Path(e.path)
            git = p / ".git"
            if git.exists():
                item = (p, "dir" if git.is_dir() else "file")
                # root is a repo -> inner repos are nested/submodules, reported separately
                (nested if root_is_repo else repos).append(item)
                continue  # never descend into a repo
            walk(p, depth + 1)

    walk(root, 1)
    return repos, nested


def _docker(root, repo_paths):
    files = []
    for base in [Path(root)] + [Path(root) / p for p in repo_paths if p != "."]:
        for g in DOCKER_GLOBS:
            for h in glob.glob(str(base / g)):
                files.append(os.path.relpath(h, root))
    files = sorted(set(files))
    services = []
    for f in files:
        if "compose" in os.path.basename(f):
            txt = read_text(Path(root) / f) or ""
            m = re.search(r"^services:\s*\n((?:[ \t]+.*\n?|\s*\n)*)", txt, re.M)
            if m:
                services += re.findall(r"^[ ]{2}([A-Za-z0-9_.-]+):", m.group(1), re.M)
    return {"present": bool(files), "files": files, "services": sorted(set(services))}


def _ci(root, repo_paths):
    out = []
    for base in ["."] + [p for p in repo_paths if p != "."]:
        for marker, kind in CI_MARKERS.items():
            if (Path(root) / base / marker).exists():
                out.append({"repo": base, "kind": kind})
    return out


def _env_files(root):
    out = []
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS] if depth < 4 else []
        for fn in filenames:
            if fn == ".env" or fn.startswith(".env.") or fn.endswith(".env"):
                out.append(os.path.normpath(os.path.join(rel, fn)))
    return sorted(out)


def _existing(root):
    root = Path(root)
    c = root / ".claude"

    def names(sub, pattern):
        d = c / sub
        if not d.is_dir():
            return []
        return sorted(p.stem if p.is_file() else p.name for p in d.glob(pattern))

    return {
        "claude_dir": c.is_dir(),
        "claude_md": (root / "CLAUDE.md").is_file(),
        "settings": (c / "settings.json").is_file(),
        "settings_local": (c / "settings.local.json").is_file(),
        "mcp_json": (root / ".mcp.json").is_file(),
        "agents": names("agents", "*.md"),
        "skills": names("skills", "*"),
        "commands": names("commands", "*.md"),
        "setup_state": (c / "setup" / "state.json").is_file(),
    }


def _legacy(root, repos):
    state = read_json(root / ".claude/setup/state.json") or {}
    answers = read_json(root / ".claude/setup/answers.json") or {}
    extra = (answers.get("values") or {}).get("legacy.paths") or ""
    extra = [x.strip() for x in re.split(r"[\n,;]+", extra) if x.strip()] if isinstance(extra, str) else extra
    sources = legacy.find_sources(root, repos, extra, (state.get("files") or {}).keys())
    sm = legacy.summary(None, sources)
    return {"legacy_found": sm["found"], "legacy": dict(sm, sources=sources)}


def _docs(root, repos):
    items = docsrc.inventory(root, repos)
    sm = docsrc.summary(items, root)
    return {"docs_found": sm["found"], "docs_outside": bool(sm["outside_repo_dirs"]), "docs": dict(sm, items=items)}


def python_cmd():
    if platform.system() == "Windows" and shutil.which("py") and not shutil.which("python3"):
        return "py -3"
    return "python3"


def _locale_lang():
    """Two-letter language of the user's locale (only used to pre-select the setup language)."""
    for k in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        v = os.environ.get(k, "")
        m = re.match(r"^([a-z]{2})(?:[_.@:-]|$)", v.lower())
        if m and v not in ("C", "POSIX"):
            return m.group(1)
    return "en"


def scan(root):
    root = Path(root).resolve()
    stacks = load_stacks()
    repos_raw, nested = find_repos(root)
    repos = [scan_repo(root, p, stacks, k) for p, k in repos_raw]
    # de-duplicate ids
    seen = {}
    for r in repos:
        if r["id"] in seen:
            seen[r["id"]] += 1
            r["id"] = f'{r["id"]}_{seen[r["id"]]}'
        else:
            seen[r["id"]] = 1
    nested_info = [os.path.relpath(p, root) for p, _ in nested]
    entries = [e for e in os.listdir(root) if not e.startswith(".")] if root.is_dir() else []
    has_code = any(r["stack"] for r in repos) or any(
        (root / m).exists() for m in ("package.json", "go.mod", "pyproject.toml", "pom.xml", "composer.json"))
    from .experts import has_database  # late: facts imports this module
    from .facts import has_api_spec
    docker = _docker(root, [r["path"] for r in repos])
    remote_kinds = sorted({r["remote_kind"] for r in repos if r["remote_kind"]})
    return {
        "root": str(root),
        "root_name": root.name,
        "root_is_git": (root / ".git").exists(),
        "locale_lang": _locale_lang(),
        "empty": len([e for e in entries if e not in ("docs", "CLAUDE.md")]) == 0,
        "has_code": has_code,
        "has_readme": any((root / n).exists() for n in ("README.md", "README")) or any(r["has_readme"] for r in repos),
        "repos": repos,
        "repo_count": len(repos),
        "code_repo_count": sum(1 for r in repos if r.get("has_code")),
        "nested_repos": nested_info,
        "docker": docker,
        "has_database": has_database(root, repos, docker["files"]),
        "has_api_spec": has_api_spec(root, repos),
        "ci": _ci(root, [r["path"] for r in repos]),
        "env_files": _env_files(root),
        "remote_kinds": remote_kinds,
        "git_detected": gitdetect.aggregate({r["id"]: r.get("git_conventions") or {} for r in repos}),
        "existing": _existing(root),
        **_legacy(root, repos),
        **_docs(root, repos),
        "tools": {t: bool(shutil.which(t)) for t in TOOLS},
        "platform": platform.system(),
        "python_cmd": python_cmd(),
    }
